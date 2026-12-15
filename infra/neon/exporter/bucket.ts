import { createHash } from "node:crypto";
import { Readable } from "node:stream";
import {
  DeleteObjectCommand,
  GetObjectCommand,
  PutObjectCommand,
  S3ServiceException,
  type S3Client,
  type S3ClientConfig,
} from "@aws-sdk/client-s3";

export const sealedLimit = 20_000_000 + 48;

export function storage(env: NodeJS.ProcessEnv): S3ClientConfig {
  const { EXPORT_ACCESS_ID: accessKeyId, EXPORT_ACCESS_SECRET: secretAccessKey } = env;
  if (!accessKeyId || !secretAccessKey) throw Error();
  return {
    credentials: { accessKeyId, secretAccessKey },
    endpoint: "https://t3.storageapi.dev",
    region: "auto",
    forcePathStyle: false,
    followRegionRedirects: false,
    maxAttempts: 1,
    requestChecksumCalculation: "WHEN_REQUIRED",
    responseChecksumValidation: "WHEN_REQUIRED",
  };
}

function key(id: string): string {
  if (!/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(id)) throw Error();
  return `${id.replaceAll("-", "")}.sealed`;
}

export class Bucket {
  private client: S3Client;
  private bucket: string;

  constructor(client: S3Client, bucket: string) {
    this.client = client;
    this.bucket = bucket;
  }

  async create(id: string, payload: Buffer): Promise<"created" | "exists" | "rejected"> {
    if (payload.length < 48 || payload.length > sealedLimit) throw Error();
    const command = new PutObjectCommand({
      Bucket: this.bucket,
      Key: key(id),
      Body: payload,
      IfNoneMatch: "*",
    });
    try {
      await this.client.send(command, { abortSignal: AbortSignal.timeout(15000) });
    } catch (error) {
      if (!(error instanceof S3ServiceException)) throw error;
      const status = error.$metadata.httpStatusCode;
      // A collision still needs verification. Timeouts and server failures
      // leave the write outcome unknown even when there is an HTTP response.
      if (status === 412) return "exists";
      if (
        status &&
        status >= 400 &&
        status < 500 &&
        status !== 408 &&
        error.name !== "RequestTimeout"
      )
        return "rejected";
      throw error;
    }
    return "created";
  }

  async read(id: string) {
    const command = new GetObjectCommand({ Bucket: this.bucket, Key: key(id) });
    const abortSignal = AbortSignal.timeout(15000);
    try {
      const { Body, ContentLength, ETag, $metadata } = await this.client.send(command, {
        abortSignal,
      });
      if (!(Body instanceof Readable)) throw Error();
      const abort = () => Body.destroy(Error());
      abortSignal.addEventListener("abort", abort, { once: true });
      try {
        if (
          $metadata.httpStatusCode !== 200 ||
          (ContentLength !== undefined && ContentLength > sealedLimit)
        )
          throw Error();
        const hash = createHash("sha256");
        let size = 0;
        for await (const chunk of Body) {
          size += chunk.length;
          if (size > sealedLimit) throw Error();
          hash.update(chunk);
        }
        if (size < 48 || (ContentLength !== undefined && size !== ContentLength)) throw Error();
        return { digest: hash.digest("hex"), tag: ETag };
      } finally {
        abortSignal.removeEventListener("abort", abort);
        Body.destroy();
      }
    } catch (error) {
      if (
        error instanceof S3ServiceException &&
        error.name === "NoSuchKey" &&
        error.$metadata.httpStatusCode === 404
      )
        return null;
      throw error;
    }
  }

  async delete(id: string, tag: string): Promise<void> {
    if (!/^"[^"\s,]{1,128}"$/.test(tag)) throw Error();
    await this.client.send(
      new DeleteObjectCommand({
        Bucket: this.bucket,
        Key: key(id),
        IfMatch: tag,
      }),
      { abortSignal: AbortSignal.timeout(15000) },
    );
  }
}
