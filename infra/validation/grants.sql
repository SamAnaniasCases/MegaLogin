-- Run as the bootstrap administrator on an isolated, disposable PG17 database.
-- Create the five login roles separately. phase4_migration owns the schema and tables.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO phase4_web, phase4_worker, phase4_backup, phase4_cleanup;
GRANT SELECT, INSERT, UPDATE, DELETE ON django_session, accounts_loginthrottle TO phase4_web;
GRANT SELECT, UPDATE ON auth_user, accounts_owner TO phase4_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON mega_megalink, mega_megaverificationattempt,
    activity_schedule, activity_execution, activity_notice TO phase4_web, phase4_worker;
GRANT SELECT, INSERT, UPDATE ON activity_sharedcalendar TO phase4_web;
GRANT SELECT ON activity_sharedcalendar TO phase4_worker;
GRANT SELECT, INSERT, UPDATE (generation, completed_at), DELETE ON activity_workerwake TO phase4_worker;
GRANT SELECT, UPDATE ON activity_batchitem TO phase4_web;
GRANT SELECT ON activity_monthlybatch TO phase4_web;
GRANT SELECT, INSERT, UPDATE ON activity_batchitem, activity_monthlybatch TO phase4_worker;
GRANT INSERT, UPDATE, DELETE, SELECT (id, link_id) ON mega_megacredential TO phase4_web;
GRANT SELECT ON mega_megacredential TO phase4_worker;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO phase4_web, phase4_worker;
GRANT SELECT, INSERT, UPDATE ON activity_backuprequest TO phase4_web, phase4_worker;
REVOKE ALL ON activity_backuprequest FROM phase4_backup, phase4_cleanup;
GRANT SELECT (id,category,status,requested_at,object_name,cleanup_pending,digest,
              attempts,next_attempt_at,claim,verified_at,payload),
      UPDATE (status,attempts,next_attempt_at,claim,verified_at,payload,cleanup_pending)
    ON activity_backuprequest TO phase4_backup;
GRANT SELECT (id,category,status,requested_at,object_name,cleanup_pending,digest,next_attempt_at),
      UPDATE (status,payload,next_attempt_at,claim,cleanup_pending) ON activity_backuprequest TO phase4_cleanup;
