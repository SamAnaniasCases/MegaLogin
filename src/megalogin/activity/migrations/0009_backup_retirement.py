from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("activity", "0008_worker_wake")]

    operations = [
        migrations.RunSQL(
            sql="""
            CREATE FUNCTION public.activity_guard_backup_retirement() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog AS $$
            BEGIN
                -- Historical verified_at survives retirement. A row check alone
                -- cannot distinguish that timestamp from a new verification.
                IF OLD.status = 'expired'
                   OR (OLD.status = 'deleting' AND NEW.status <> 'expired')
                   OR (current_user = 'phase4_cleanup' AND OLD.status <> 'deleting'
                       AND NEW.status <> 'deleting') THEN
                    RAISE check_violation USING MESSAGE = 'Invalid backup status transition';
                END IF;
                RETURN NEW;
            END;
            $$;

            CREATE TRIGGER activity_backup_retirement
            BEFORE UPDATE OF status ON public.activity_backuprequest
            FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status)
            EXECUTE FUNCTION public.activity_guard_backup_retirement();
            """,
            reverse_sql="""
            DROP TRIGGER activity_backup_retirement ON public.activity_backuprequest;
            DROP FUNCTION public.activity_guard_backup_retirement();
            """,
        )
    ]
