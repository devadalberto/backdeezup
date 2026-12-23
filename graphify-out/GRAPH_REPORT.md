# Graph Report - backdeezup  (2026-12-22)

## Corpus Check
- 257 files · ~229,883 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 13 file(s) not represented in the graph (top: (none) 7, .sample 1, .bak 1)

## Summary
- 3484 nodes · 7979 edges · 207 communities (160 shown, 47 thin omitted)
- Extraction: 91% EXTRACTED · 9% INFERRED · 0% AMBIGUOUS · INFERRED: 729 edges (avg confidence: 0.93)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `94cd88c0`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- GmailMessage
- django_utils
- json
- backend_django/schemas.py
- tests_cleanup_pause.py
- Changelog
- send
- media_vault/tests.py
- urls.py
- google_media_backup/api.py
- tests_search.py
- VaultImage
- media_vault/models.py
- google_gmail_backup/__init__.py
- removals.py
- tests_setup_internals.py
- is_cleanup_paused
- workspace_views.py
- tests_export.py
- tests_ratelimit.py
- google_gmail_backup/tests_labels.py
- MediaItem
- health.py
- tests_restore.py
- google_gmail_backup/api.py
- tests_resumable_download.py
- gen_config_ref.py
- oauth.py
- setup/views.py
- CleanupRule
- task_gmail_incremental_sync
- RunLog
- services_gmail.py
- apply_rule
- tests_documents.py
- gh-pages.yml
- io
- tests_recognize.py
- dashboard.py
- import_media.py
- django_db
- documents.py
- reader.py
- RuleCondition
- services_batch.py
- tests_cleanup_safeguards.py
- os
- tests_undo_protect.py
- wagtail_hooks.py
- CleanupAuditLog
- space.py
- google_gmail_backup/restore.py
- tests_setup.py
- core/tasks.py
- templatetags/workspace.py
- Project Comparison: Gmail Cleanup vs BackDeezUp
- with
- gmail_service
- services_google.py
- apply_protected_sender_rules
- tests_workspace.py
- get_or_create_state
- GmailAPITest
- FakeGmail
- with
- tests_library.py
- tests_storage.py
- reader_views.py
- search.py
- tests_space.py
- MetadataSnapshot
- Command
- extract_attachments.py
- core/tests_labels.py
- tests_analyze_mail_patterns.py
- space_views.py
- GmailProgressAPITest
- DriveAsset
- django_apps
- actions.py
- google_gmail_backup/tasks.py
- GmailSyncState
- State Machine
- core/workspace.py
- read
- tests_unit.py
- API Reference
- Operations Manual
- FakeGmail
- BackDeezUp
- humanize_error
- dashboard_export
- rules.js
- tests_actions.py
- pytest
- review.js
- safe_eml_path
- celery
- uses
- IntegrityRun
- storage.py
- tests_part_cleanup.py
- GmailMessageAdmin
- htmx_views.py
- _run
- DriveAPITest
- Configuration
- jobs
- local-podman.sh
- unittest_mock
- django_db_models_deletion
- services_rules.py
- Command
- Acknowledgements
- GOALS_TODOS.md
- Deployment
- name
- get_authenticated_email
- analyze_mail_patterns.py
- google_gmail_backup/models.py
- install.sh
- django_utils_timezone
- prepare
- caddy
- healthcheck
- Contributing
- Quick Start
- Upgrading
- BackDeezUp — URL Index (PDX-CL1)
- google_gmail_backup/admin.py
- save
- Gmail
- depends_on
- Installation
- [0.2.0] - 2026-05-13
- Disaster Recovery
- steps
- db
- volumes
- nginx
- Authentication
- Releases
- BackDeezUp
- app.js
- ops.js
- task_free_space
- Call
- media_vault/migrations/0001_initial.py
- celerybeat
- web
- Makefile reference
- upgrade.sh
- SuggestedRuleAdmin
- box
- services
- Authenticate (headless server — no browser on server)
- First-time deployment
- Dev Quickstart
- Gmail Pipeline
- Drive / Photos Pipeline
- postgres
- fake_enqueue
- download
- environment
- Database Backup / Restore
- on
- Migration
- unread_documents
- 0014_fill_normalized_senders.py
- 0017_removals.py
- test_each_state_says_what_really_happened
- Command
- listing_controls.js
- Google Cloud setup
- cleanup_paused_handler
- 0002_integrityrun.py
- 0008_add_last_error_to_sync_state.py
- 0010_add_token_path_to_sync_state.py
- dev.sh script
- AGENTS.md
- CLAUDE.md
- GEMINI.md
- setup.md
- entrypoint.sh
- autostart.sh
- gen-dev-certs.sh
- backdeezup

## God Nodes (most connected - your core abstractions)
1. `GmailMessage` - 186 edges
2. `DriveAsset` - 104 edges
3. `GmailSyncState` - 72 edges
4. `CleanupRule` - 69 edges
5. `apply_rule()` - 55 edges
6. `task_gmail_incremental_sync()` - 54 edges
7. `CleanupAuditLog` - 50 edges
8. `humanize_error()` - 43 edges
9. `RunLog` - 40 edges
10. `ProtectedSender` - 37 edges

## Surprising Connections (you probably didn't know these)
- `Changed` --references--> `humanize_error()`  [INFERRED]
  CHANGELOG.md → backend_django/core/errors.py
- `1000-line limit. No line limit here. Dispatcher: GOALS.md. Runbooks: GOALS_TODOS.md.` --references--> `refresh()`  [INFERRED]
  docs/ai-dev/GOALS_DONE.md → backend_django/core/static/workspace/ops.js
- `Scenario: lost `MEDIA_ROOT` only (database intact)` --references--> `task_integrity_check()`  [INFERRED]
  docs/disaster-recovery.md → backend_django/core/tasks.py
- `POST /sync/import` --references--> `MediaItem`  [INFERRED]
  docs/api.md → backend_django/google_media_backup/models.py
- `POST /sync/verify` --references--> `MediaItem`  [INFERRED]
  docs/api.md → backend_django/google_media_backup/models.py

## Import Cycles
- None detected.

## Communities (207 total, 47 thin omitted)

### Community 0 - "GmailMessage"
Cohesion: 0.06
Nodes (23): status(), usage(), GmailMessage, Meta, State, task_gmail_reconcile(), task_purge_expired_soft_deletes(), IncrementalSyncTrashAddedTest (+15 more)

### Community 1 - "django_utils"
Cohesion: 0.04
Nodes (11): AdminTemplateDuplicateH1Test, CleanupRuleRatelimitTest, ConcurrentDownloaderTest, EmptyTrashGuardTest, ErrorResponseTest, GmailApiDownload404Test, GmailLoopLogicTest, GmailPipelineCommandTest (+3 more)

### Community 2 - "json"
Cohesion: 0.07
Nodes (29): ConnectionErrorLike, _http_error(), OperationalErrorLike, test_exception_mapping(), test_text_mapping(), test_unknown_exception_keeps_raw_text_in_code(), test_unknown_text_fallback(), staff_client() (+21 more)

### Community 3 - "backend_django/schemas.py"
Cohesion: 0.06
Nodes (37): BulkMediaDecisionPayload, DriveDiscoverParams, DriveDownloadParams, ErrorDetail, ErrorResponse, GmailDiscoverParams, GmailSyncParams, LooseSchema (+29 more)

### Community 4 - "tests_cleanup_pause.py"
Cohesion: 0.06
Nodes (28): BackupUserAdmin, Context, Custom User Model Migration Guide, For a fresh deployment (no existing data), For an existing deployment with users already in the DB, Verify, BackupUser, Meta (+20 more)

### Community 5 - "Changelog"
Cohesion: 0.04
Nodes (45): [0.10.0] - 2026-05-16, [0.1.0] - 2026-05-12, [0.2.0] - 2026-05-13, [0.3.0] - 2026-05-13, [0.4.0] - 2026-05-13, [0.4.1] - 2026-05-13, [0.4.2] - 2026-05-13, [0.5.1] - 2026-05-14 (+37 more)

### Community 6 - "send"
Cohesion: 0.08
Nodes (27): _already_sent_this_hour(), _dedup_key(), send(), _send_discord(), _send_email(), _send_slack(), _send_webhook(), local_cache() (+19 more)

### Community 7 - "media_vault/tests.py"
Cohesion: 0.06
Nodes (7): ExifStripTest, _has_exif(), _make_minimal_jpeg(), make_staff(), MediaMetadataModelTest, StreamVideoSecurityTest, VideoStreamingTest

### Community 8 - "urls.py"
Cohesion: 0.09
Nodes (20): build_cards(), overall_status(), run_checks(), disconnect(), scope_list(), status(), banner(), free_gb() (+12 more)

### Community 9 - "google_media_backup/api.py"
Cohesion: 0.09
Nodes (25): gmail_discover(), gmail_push_webhook(), rule_execute(), rules_run_all(), AssetOut, auth_connect(), export_assets(), FilterIn (+17 more)

### Community 10 - "tests_search.py"
Cohesion: 0.09
Nodes (29): _mail(), root(), _save(), staff(), test_attachments_are_downloads(), test_body_response_is_sandboxed(), test_every_page_needs_staff_and_is_read_only(), test_filters_and_attachment_index() (+21 more)

### Community 11 - "VaultImage"
Cohesion: 0.08
Nodes (17): next_undecided(), record_decision(), vault_status(), MediaDecision, Meta, VaultImage, Meta, VaultMedia (+9 more)

### Community 12 - "media_vault/models.py"
Cohesion: 0.06
Nodes (24): test_an_album_shows_only_the_chosen_items(), VaultRendition, Meta, AudioBlock, Meta, CaptionedImageBlock, Meta, GalleryBlock (+16 more)

### Community 13 - "google_gmail_backup/__init__.py"
Cohesion: 0.07
Nodes (7): Command, Command, _scan(), _summary(), GmailAttachmentText, Meta, _save()

### Community 14 - "removals.py"
Cohesion: 0.09
Nodes (19): change(), _message_ids(), refresh_labels(), GmailEvent, Kind, Meta, Source, catch_up_if_needed() (+11 more)

### Community 15 - "tests_setup_internals.py"
Cohesion: 0.09
Nodes (17): ScheduleForm, ServicesForm, apply_schedule(), _run_drive_pipeline(), _run_gmail_pipeline(), run_test_backup(), test_apply_schedule_rejects_unknown_preset(), test_apply_schedule_uses_configured_time_zone() (+9 more)

### Community 16 - "is_cleanup_paused"
Cohesion: 0.08
Nodes (15): task_verify_files(), test_chains_build_from_existing_tasks(), download_photos_item(), is_cleanup_paused(), task_docs_discover(), task_docs_download_batch(), task_docs_import_vault(), task_drive_commit_delete() (+7 more)

### Community 17 - "workspace_views.py"
Cohesion: 0.11
Nodes (21): is_paused(), disk(), file_path(), files(), not_saved(), problems(), saved_per_day(), backup() (+13 more)

### Community 18 - "tests_export.py"
Cohesion: 0.14
Nodes (27): resolve_export_items(), ExportJob, Meta, Status, task_run_export(), _drive_asset(), _gmail_msg(), _sha256() (+19 more)

### Community 19 - "tests_ratelimit.py"
Cohesion: 0.11
Nodes (21): download_slot(), _incr(), release_download_slot(), _try_acquire_slot(), wait_for_download_slot(), wait_for_rate_limit(), local_cache(), no_sleep() (+13 more)

### Community 20 - "google_gmail_backup/tests_labels.py"
Cohesion: 0.12
Nodes (32): restore_to_gmail(), _error(), _labels(), _mail(), _position(), _saved_names(), test_a_copy_already_in_gmail_is_used_instead_of_a_second_upload(), test_a_copy_saved_separately_is_left_alone() (+24 more)

### Community 21 - "MediaItem"
Cohesion: 0.07
Nodes (33): MediaItem, Meta, Architecture, Critical invariants, Data model, Deployment topology, Full request / response sequence, Key files (+25 more)

### Community 22 - "health.py"
Cohesion: 0.10
Nodes (25): connection(), check_beat(), check_celery_worker(), check_database(), check_failed_tasks(), check_media_write(), check_migrations(), check_oauth() (+17 more)

### Community 23 - "tests_restore.py"
Cohesion: 0.15
Nodes (24): _copy_one(), _next_available_name(), _preferred_mtime(), resolve_dest_root(), restore_items(), _restore_root(), sha256_file(), task_restore_smoke_test() (+16 more)

### Community 24 - "google_gmail_backup/api.py"
Cohesion: 0.08
Nodes (20): cleanup_paused_handler(), export_audit_log(), export_messages(), get_audit_log(), gmail_incremental(), gmail_label(), gmail_profile(), gmail_progress() (+12 more)

### Community 25 - "tests_resumable_download.py"
Cohesion: 0.11
Nodes (20): download_file(), _download_file_resumable(), download_or_export_file(), fake_session(), _install(), _FakeResponse, _FakeSession, test_416_at_full_size_is_treated_as_already_complete() (+12 more)

### Community 26 - "gen_config_ref.py"
Cohesion: 0.09
Nodes (13): _settings_time_zone(), test_time_zone_default_unchanged(), test_time_zone_from_env(), main(), build_block(), collect_compose_vars(), collect_django_vars(), _find_config_calls() (+5 more)

### Community 27 - "oauth.py"
Cohesion: 0.09
Nodes (15): oauth_callback(), build(), _build_flow(), _clear_session(), handle_callback(), is_our_callback(), pop_return_to(), start() (+7 more)

### Community 28 - "setup/views.py"
Cohesion: 0.12
Nodes (18): is_first_run(), SetupState, Meta, Step, CreateAdminForm, can_continue(), run_checks(), _advance() (+10 more)

### Community 29 - "CleanupRule"
Cohesion: 0.08
Nodes (15): rule_states(), rules(), staff(), test_a_condition_gmail_cannot_search_for_is_refused(), test_a_rule_without_conditions_is_refused(), test_a_saved_rule_that_matches_all_mail_is_marked(), test_enabled_rules_read_as_paused_while_cleanup_is_paused(), test_looking_at_the_pages_never_changes_a_rule() (+7 more)

### Community 30 - "task_gmail_incremental_sync"
Cohesion: 0.20
Nodes (25): trash_message(), task_gmail_incremental_sync(), _raw(), events(), get(), start(), test_a_404_in_the_message_id_is_not_a_deletion(), test_an_error_is_not_taken_for_a_deletion() (+17 more)

### Community 31 - "RunLog"
Cohesion: 0.09
Nodes (16): task_check_backup_freshness(), test_disabled_by_default(), test_fresh_backup_does_not_notify(), test_no_runs_at_all_is_stale(), test_stale_backup_notifies(), MediaItemAdmin, RunLogAdmin, ops_console() (+8 more)

### Community 32 - "services_gmail.py"
Cohesion: 0.14
Nodes (14): gmail_download(), _process(), log_if_spam(), mark_if_trashed(), eml_dir(), eml_path(), ensure_eml_path(), extract_headers() (+6 more)

### Community 33 - "apply_rule"
Cohesion: 0.08
Nodes (6): rule_dry_run(), Command, apply_rule(), CleanupRulesEngineTest, AuditLogTest, ProtectedSenderExclusionTest

### Community 34 - "tests_documents.py"
Cohesion: 0.16
Nodes (22): index_attachments(), index_message(), _docx_bomb(), _ids(), _index(), _locked(), old(), _sample() (+14 more)

### Community 35 - "gh-pages.yml"
Cohesion: 0.07
Nodes (31): runs-on, steps, concurrency, cancel-in-progress, group, environment, needs, runs-on (+23 more)

### Community 36 - "io"
Cohesion: 0.10
Nodes (12): _add_tar_member(), _add_zip_member(), _gmail_arcname(), _HashingReader, iter_archive_stream(), _manifest_bytes(), _media_arcname(), _add_gmail() (+4 more)

### Community 37 - "tests_recognize.py"
Cohesion: 0.13
Nodes (18): Command, check(), _alone(), waiting(), work(), task_recognize_scans(), _recognize(), test_a_message_that_cannot_be_indexed_does_not_block_the_queue() (+10 more)

### Community 38 - "dashboard.py"
Cohesion: 0.11
Nodes (22): backup_status(), cleanup_state(), _fmt_bytes(), _fmt_duration(), items_per_source(), next_run(), recent_errors(), run_progress() (+14 more)

### Community 39 - "import_media.py"
Cohesion: 0.10
Nodes (9): trigger_import(), _exif_date(), _mp4_date(), taken_at_from_file(), _attach_file(), Command, _document_name(), _guess_mime() (+1 more)

### Community 40 - "django_db"
Cohesion: 0.07
Nodes (14): Migration, Migration, Migration, Migration, Migration, Migration, Migration, Migration (+6 more)

### Community 41 - "documents.py"
Cohesion: 0.13
Nodes (13): _doc(), _docx(), _main(), _pdf(), Reader, _receive(), _send(), _text() (+5 more)

### Community 42 - "reader.py"
Cohesion: 0.14
Nodes (18): Attachment, attachment_data(), _attachment_parts(), attachments(), body(), _chunks(), clean_filename(), _clean_style() (+10 more)

### Community 43 - "RuleCondition"
Cohesion: 0.10
Nodes (13): rule_builder_preview(), rule_builder_save(), Command, RuleCondition, Field, Logic, Meta, Operator (+5 more)

### Community 44 - "services_batch.py"
Cohesion: 0.13
Nodes (15): Command, _address(), batch_messages(), BatchError, _check_second_copy(), get_batch(), _live(), prepare_batch() (+7 more)

### Community 45 - "tests_cleanup_safeguards.py"
Cohesion: 0.14
Nodes (21): dry_run_confirmation_error(), _msg(), rule(), staff_client(), test_apply_rule_dry_run_sets_last_dry_run_at(), test_confirmation_disabled_via_setting(), test_confirmation_error_when_count_mismatch(), test_confirmation_error_when_dry_run_stale() (+13 more)

### Community 46 - "os"
Cohesion: 0.13
Nodes (10): prune_old_dumps(), task_db_backup(), test_prune_ignores_non_dump_files(), test_prune_keep_last_zero_deletes_everything(), test_prune_keeps_newest_n_and_deletes_the_rest(), test_prune_on_missing_directory_is_a_noop(), test_task_calls_pg_dump_and_prunes(), test_task_skips_when_disabled() (+2 more)

### Community 47 - "tests_undo_protect.py"
Cohesion: 0.19
Nodes (20): protect_sender_endpoint(), protect_sender(), undo_audit_log(), _audit(), staff_client(), test_protect_endpoint_creates_row(), test_protect_sender_creates_row(), test_protect_sender_is_idempotent_and_keeps_existing_settings() (+12 more)

### Community 48 - "wagtail_hooks.py"
Cohesion: 0.09
Nodes (10): back_to_app(), LimitableIndexView, listing_controls_js(), MediaDecisionViewSet, MediaVaultGroup, theme_css(), VaultDocumentViewSet, VaultImageViewSet (+2 more)

### Community 49 - "CleanupAuditLog"
Cohesion: 0.11
Nodes (13): gmail_dashboard(), gmail_ops(), gmail_rule_builder(), _rules(), undo_audit_log_endpoint(), Command, CleanupAuditLog, Meta (+5 more)

### Community 50 - "space.py"
Cohesion: 0.14
Nodes (16): CleanupItem, Meta, Outcome, _copy_problem(), _explain(), _move(), _moved(), _put_back() (+8 more)

### Community 51 - "google_gmail_backup/restore.py"
Cohesion: 0.11
Nodes (13): GmailLabel, Meta, _back_in_gmail(), _find_copy(), _get(), _insert(), _label_ids(), _lines() (+5 more)

### Community 52 - "tests_setup.py"
Cohesion: 0.13
Nodes (16): check_oauth_client(), check_redirect_uri(), check_tls(), _reuse(), test_admin_creation_logs_in_and_advances_to_services(), test_admin_form_rejects_mismatched_and_weak_passwords(), test_admin_step_redirects_back_to_welcome_if_not_reached(), test_check_oauth_client_present() (+8 more)

### Community 53 - "core/tasks.py"
Cohesion: 0.16
Nodes (15): _hash_file(), _sample_ids(), task_import_media(), task_integrity_check(), _drive_asset(), _gmail_message(), staff_client(), test_backed_up_states_match_docs() (+7 more)

### Community 54 - "templatetags/workspace.py"
Cohesion: 0.12
Nodes (11): address(), _day(), file_icon(), file_kind(), icon(), person(), schedule(), when() (+3 more)

### Community 55 - "Project Comparison: Gmail Cleanup vs BackDeezUp"
Cohesion: 0.08
Nodes (24): Admin Enhancements, API Enhancements, Architectural Philosophy, BackDeezUp, BackDeezUp Strengths, BackDeezUp Weaknesses, Concrete Changes Needed in BackDeezUp, Executive Summary (+16 more)

### Community 56 - "with"
Cohesion: 0.08
Nodes (24): runs-on, steps, jobs, build-and-release, name, on, push, permissions (+16 more)

### Community 57 - "gmail_service"
Cohesion: 0.11
Nodes (11): gmail_empty_trash(), Command, batch_delete_messages(), batch_trash_messages(), delete_message_permanent(), get_message_full(), gmail_service(), list_message_ids() (+3 more)

### Community 58 - "services_google.py"
Cohesion: 0.12
Nodes (11): _authed_creds(), _cleanup_partial(), CleanupPaused, _download_file_plain(), _download_photos_item_legacy(), drive_service(), _export_file_plain(), list_common_files() (+3 more)

### Community 59 - "apply_protected_sender_rules"
Cohesion: 0.11
Nodes (10): apply_protected_senders(), get_scheduler(), job_apply_protected_senders(), job_gmail_incremental_sync(), job_run_cleanup_rules(), start_scheduler(), batch_modify_labels(), list_history() (+2 more)

### Community 60 - "tests_workspace.py"
Cohesion: 0.13
Nodes (13): workspace(), _file(), _mail(), signed_in(), staff(), test_files_download_only_from_the_media_folder(), test_files_filter_and_sort(), test_labels_count_nested_mail_once() (+5 more)

### Community 61 - "get_or_create_state"
Cohesion: 0.27
Nodes (17): get_or_create_state(), _create_admin_and_login(), _state_at(), test_connect_start_uses_oauth_start_with_wizard_return_to(), test_connect_step_blocked_before_services(), test_connect_step_shows_status_and_blocks_continue_until_connected(), test_full_oauth_round_trip_returns_to_wizard_not_dashboard(), test_full_wizard_flow_end_to_end() (+9 more)

### Community 62 - "GmailAPITest"
Cohesion: 0.09
Nodes (4): GmailAPITest, GmailAttachmentTest, GmailMessageModelTest, GmailSyncStateTest

### Community 64 - "with"
Cohesion: 0.09
Nodes (23): with, cache-dependency-glob, category, enable-cache, exit-code, format, ignore-unfixed, image (+15 more)

### Community 65 - "tests_library.py"
Cohesion: 0.19
Nodes (16): VaultDocument, Meta, _asset(), _jpeg(), media_root(), _run(), staff(), test_cms_lists_search_and_vault_ops() (+8 more)

### Community 66 - "tests_storage.py"
Cohesion: 0.15
Nodes (10): storage_guard(), _set_usage(), test_dashboard_card_shape(), test_estimated_days_remaining_unknown_without_history(), test_guard_block_reason_respects_enabled_flag(), test_status_thresholds(), test_storage_guard_decorator_fires_disk_low_notification(), test_storage_guard_decorator_passthrough_when_disabled() (+2 more)

### Community 67 - "reader_views.py"
Cohesion: 0.23
Nodes (13): names(), attachment_list(), _list(), mail_attachment(), mail_body(), mail_detail(), mail_download(), mail_list() (+5 more)

### Community 68 - "search.py"
Cohesion: 0.16
Nodes (10): GmailMessageText, Meta, add_documents(), _at(), excerpt(), _match(), store(), _store() (+2 more)

### Community 69 - "tests_space.py"
Cohesion: 0.22
Nodes (17): start(), summary(), error(), outcomes(), ready(), test_a_move_whose_answer_was_lost_can_still_be_put_back(), test_a_problem_stops_the_run_and_it_can_carry_on(), test_cancel_removes_only_the_list() (+9 more)

### Community 70 - "MetadataSnapshot"
Cohesion: 0.13
Nodes (4): LooseSchema, MetadataSnapshot, StrictSchema, TestMetadataSnapshot

### Community 71 - "Command"
Cohesion: 0.15
Nodes (6): matching_ids(), Command, _day(), _mbox(), find(), find()

### Community 72 - "extract_attachments.py"
Cohesion: 0.13
Nodes (8): _attachment_dir(), Command, _process(), _parse_eml(), _safe_filename(), _sha256(), GmailAttachment, Meta

### Community 73 - "core/tests_labels.py"
Cohesion: 0.17
Nodes (10): recent_items(), _has_both_proofs(), item_label(), state_label(), test_error_field_means_failed(), test_every_real_state_has_a_label(), test_plan_labels(), test_recent_items_and_page_render_chips() (+2 more)

### Community 74 - "tests_analyze_mail_patterns.py"
Cohesion: 0.29
Nodes (14): SuggestedRule, Meta, SignalType, _msg(), _run(), test_dismissed_suggestion_is_not_resurfaced(), test_domain_already_covered_by_enabled_rule_is_skipped(), test_list_unsubscribe_creates_suggestion() (+6 more)

### Community 75 - "space_views.py"
Cohesion: 0.18
Nodes (11): group_totals(), groups(), heading(), kept_reasons(), runs(), senders(), _page(), review() (+3 more)

### Community 76 - "GmailProgressAPITest"
Cohesion: 0.12
Nodes (4): GmailDownload404Test, GmailErrorFieldNotNullTest, GmailProgressAPITest, make_message()

### Community 77 - "DriveAsset"
Cohesion: 0.21
Nodes (14): DriveAsset, Meta, State, _asset(), drive(), staff(), _states(), test_commit_delete_handles_every_file() (+6 more)

### Community 78 - "django_apps"
Cohesion: 0.11
Nodes (5): AccountsConfig, CoreConfig, GoogleGmailBackupConfig, GoogleMediaBackupConfig, MediaVaultConfig

### Community 79 - "actions.py"
Cohesion: 0.12
Nodes (7): _retry_failed(), run_action(), set_paused(), _verify_files(), guard_block_reason(), is_guard_enabled(), test_real_actions_call_delay_on_existing_tasks()

### Community 80 - "google_gmail_backup/tasks.py"
Cohesion: 0.18
Nodes (8): catch_up_if_needed(), _acquire_lock(), _full_sync(), _release_lock(), task_apply_protected_senders(), task_gmail_download_batch(), task_run_cleanup_rules(), Scheduled Tasks (Celery Beat)

### Community 81 - "GmailSyncState"
Cohesion: 0.24
Nodes (13): GmailSyncState, Meta, full_sync(), _cursor(), _http(), _known(), test_a_listing_keeps_an_existing_position(), test_a_new_install_gets_a_position() (+5 more)

### Community 82 - "State Machine"
Cohesion: 0.11
Nodes (16): DELETE_PENDING, DELETED, Deletion modes, DISCOVERED, DOWNLOADED, Gmail Message States, IMPORTED, Notes (+8 more)

### Community 83 - "core/workspace.py"
Cohesion: 0.16
Nodes (10): test_backup_verdict(), backup_state(), state(), last_check(), mail_folders(), menu(), next_sync(), of_type() (+2 more)

### Community 84 - "read"
Cohesion: 0.19
Nodes (14): Found, read(), _picture(), _scan(), test_a_damaged_file_says_so(), test_a_page_scanned_the_wrong_way_round_is_read(), test_a_picture_in_a_word_file_is_read(), test_a_program_that_fails_is_not_taken_for_an_empty_page() (+6 more)

### Community 85 - "tests_unit.py"
Cohesion: 0.14
Nodes (4): TestDeterministicPath, TestGoogleExportMap, TestMimeClassification, TestSha256File

### Community 86 - "API Reference"
Cohesion: 0.12
Nodes (16): API Reference, Asset listing, Authentication, Discovery, Error responses, GET /assets, Pipeline, POST /auth/connect (+8 more)

### Community 87 - "Operations Manual"
Cohesion: 0.12
Nodes (17): Browse media, Celery, Daily Operations (Celery handles automatically), Empty Gmail trash, Free up space (pick senders yourself), Gmail Cleanup, Import backed-up files into Wagtail, Make Targets Reference (+9 more)

### Community 88 - "FakeGmail"
Cohesion: 0.17
Nodes (3): FakeGmail, execute(), change()

### Community 89 - "BackDeezUp"
Cohesion: 0.12
Nodes (16): Back up BackDeezUp itself, BackDeezUp, Browse, Choose what to back up, Cleanup, Connect Google, First backup, Install (+8 more)

### Community 90 - "humanize_error"
Cohesion: 0.28
Nodes (10): _disk_full(), _exception_text(), _from_exception_type(), _from_http_status(), _from_text_markers(), _http_status(), humanize_error(), _quota() (+2 more)

### Community 91 - "dashboard_export"
Cohesion: 0.19
Nodes (6): archive_content_type(), archive_filename(), async_item_threshold(), test_async_item_threshold_reads_setting(), dashboard_export(), DriveAssetAdmin

### Community 92 - "rules.js"
Cohesion: 0.18
Nodes (11): add(), choice(), conditions(), EXAMPLES, FIELDS, fill(), JOINS, lines (+3 more)

### Community 93 - "tests_actions.py"
Cohesion: 0.23
Nodes (11): test_broker_failure_is_humanized_503(), test_csrf_enforced(), test_double_click_says_already_running(), test_each_action_enqueues_once_and_returns_task_id(), test_get_not_allowed_and_anonymous_redirected(), test_htmx_request_gets_html_fragment(), test_pause_blocks_buttons_and_resume_restores(), test_progress_card_leaves_out_what_is_not_computable() (+3 more)

### Community 94 - "pytest"
Cohesion: 0.24
Nodes (10): test_everything_from_one_sender_includes_important_and_labelled_mail_only_from_that_domain(), test_interrupted_run_can_be_undone_and_restored_mail_stays_out_of_the_rules(), test_limit_is_capped(), test_paused_refuses_before_any_change(), test_prepare_lists_the_oldest_and_changes_nothing(), test_risky_mail_never_gets_into_a_batch(), test_rule_run_can_be_undone_and_leaves_blank_senders_alone(), test_saving_selected_fields_keeps_the_sender_searchable() (+2 more)

### Community 95 - "review.js"
Cohesion: 0.23
Nodes (13): back(), buttons, choose(), get(), heading, next(), past, render() (+5 more)

### Community 96 - "safe_eml_path"
Cohesion: 0.19
Nodes (8): Command, _scan(), load(), safe_eml_path(), _one(), extract(), read_documents(), storable()

### Community 97 - "celery"
Cohesion: 0.14
Nodes (14): build, command, deploy, env_file, image, restart, volumes, deploy (+6 more)

### Community 98 - "uses"
Cohesion: 0.16
Nodes (14): lint, sast-safety, trivy, container, runs-on, steps, container, runs-on (+6 more)

### Community 99 - "IntegrityRun"
Cohesion: 0.23
Nodes (7): IntegrityRun, Meta, build_report(), _drive_summary(), _gmail_summary(), _latest_integrity_run(), _missing_on_disk()

### Community 100 - "storage.py"
Cohesion: 0.19
Nodes (5): _avg_daily_growth_bytes(), _avg_item_bytes(), estimated_days_remaining(), storage_guard(), wrapper()

### Community 101 - "tests_part_cleanup.py"
Cohesion: 0.29
Nodes (7): _cleanup_stale_part_files(), test_exactly_at_boundary_is_kept(), test_ignores_non_part_files_regardless_of_age(), test_missing_root_is_a_noop(), test_removes_only_part_files_older_than_max_age(), test_task_integrity_check_reports_and_removes_stale_parts(), _touch()

### Community 103 - "htmx_views.py"
Cohesion: 0.21
Nodes (3): htmx_audit_log(), htmx_cleanup_status(), htmx_gmail_progress()

### Community 104 - "_run"
Cohesion: 0.15
Nodes (7): Interrupted, _pdf_page(), _run(), Unavailable, _words(), test_a_killed_program_is_told_apart_from_a_bad_file(), test_the_programs_get_no_secrets_and_cannot_write_files()

### Community 106 - "Configuration"
Cohesion: 0.15
Nodes (13): Admin UI labels, Application (`backend_django/`, read via python-decouple), Common mistakes, Compose ports / bind address (Phase 39), Configuration, CORS / CSRF, Deletion & pipeline behaviour, Django core (+5 more)

### Community 107 - "jobs"
Cohesion: 0.17
Nodes (12): env, DATABASE_URL, DEBUG, DJANGO_SECRET_KEY, GOOGLE_ENCRYPTION_KEY, jobs, test, name (+4 more)

### Community 108 - "local-podman.sh"
Cohesion: 0.41
Nodes (12): cleanup_paused(), die(), running(), local-podman.sh script, sql(), start(), status(), stop() (+4 more)

### Community 109 - "unittest_mock"
Cohesion: 0.24
Nodes (6): _cleanup_not_paused(), mock_drive_service(), mock_gmail_service(), mock_photos_service(), sample_drive_asset(), sample_gmail_message()

### Community 110 - "django_db_models_deletion"
Cohesion: 0.17
Nodes (5): Migration, Migration, Migration, Migration, Migration

### Community 111 - "services_rules.py"
Cohesion: 0.18
Nodes (6): untrash_message(), _get_or_create_label(), _is_protected(), _normalize_email(), _protected_emails(), _sync_attachment_guard_condition()

### Community 113 - "Acknowledgements"
Cohesion: 0.17
Nodes (11): Acknowledgements, AI collaboration, Code quality, Core framework, Documentation, Google integration, Infrastructure, Knowledge graph (+3 more)

### Community 114 - "GOALS_TODOS.md"
Cohesion: 0.17
Nodes (11): Add a unit test: MetadataSnapshot(**snapshot_dict) must not raise, Full phase commands for GOALS.md dispatcher. Read-only reference., GOALS_TODOS.md -- backdeezup operations runbook, Import the same image from two sources, Live phase tracking is in TODO.md -- update checkboxes there, not here., Manually verify: run rules twice simultaneously — second should get 409, Test with a single SOFT_DELETED message that has raw_path set, Verify DB state updated (new gmail_id stored or flagged) (+3 more)

### Community 115 - "Deployment"
Cohesion: 0.17
Nodes (12): Bind address (Phase 39), Deployment, Drive + Photos backup pipeline, Gmail backup pipeline, Non-root container (Phase 41), One-line install (Phase 49), Ongoing operations, Prerequisites (+4 more)

### Community 116 - "name"
Cohesion: 0.18
Nodes (12): sast-bandit, trivy-fs, security-events, container, permissions, runs-on, steps, name (+4 more)

### Community 117 - "get_authenticated_email"
Cohesion: 0.25
Nodes (3): catch_up(), Command, get_authenticated_email()

### Community 118 - "analyze_mail_patterns.py"
Cohesion: 0.24
Nodes (3): Command, _domain(), _signals_for()

### Community 119 - "google_gmail_backup/models.py"
Cohesion: 0.22
Nodes (3): Migration, Migration, Migration

### Community 120 - "install.sh"
Cohesion: 0.42
Nodes (10): confirm(), fetch(), gen_secret_fernet(), gen_secret_hex(), log(), note(), redact(), run() (+2 more)

### Community 121 - "django_utils_timezone"
Cohesion: 0.20
Nodes (4): Migration, Migration, Migration, Migration

### Community 122 - "prepare"
Cohesion: 0.27
Nodes (6): could_go(), _in_gmail(), keep_reason(), prepare(), protected_senders(), test_mail_worth_keeping_is_never_offered_or_moved()

### Community 123 - "caddy"
Cohesion: 0.20
Nodes (10): depends_on, environment, image, ports, profiles, restart, volumes, CADDY_TLS_MODE (+2 more)

### Community 124 - "healthcheck"
Cohesion: 0.51
Nodes (10): healthcheck, healthcheck, healthcheck, interval, retries, start_period, test, timeout (+2 more)

### Community 125 - "Contributing"
Cohesion: 0.20
Nodes (10): AI agent coordination, Code conventions, Contributing, Development workflow, Getting started, Knowledge graph, Local dev vs. production, Pull requests (+2 more)

### Community 126 - "Quick Start"
Cohesion: 0.20
Nodes (10): 1. Clone and configure, 2. Place Google credentials, 3. Generate TLS certificates, 4. Pre-flight check, 5. Build and start, 6. Authenticate with Google, 7. Seed rules and run initial backup, 8. Browse (+2 more)

### Community 127 - "Upgrading"
Cohesion: 0.20
Nodes (9): After `make up`, check the health page, New `.env` variables after an upgrade, One-time step: upgrading onto the non-root image (Phase 41), Rolling back, The easy way: `scripts/upgrade.sh` (Phase 49), The steps by hand, every time, Upgrade checklist, Upgrading (+1 more)

### Community 128 - "BackDeezUp — URL Index (PDX-CL1)"
Cohesion: 0.20
Nodes (9): API Docs (Django Ninja interactive), BackDeezUp — URL Index (PDX-CL1), Drive / Photos API (`/api/`), External / Docs, Gmail API (`/api/gmail/`), HTMX fragments (internal, used by templates), Media Vault API (`/api/vault/`), OAuth (+1 more)

### Community 129 - "google_gmail_backup/admin.py"
Cohesion: 0.31
Nodes (5): CleanupAuditLogAdmin, GmailAttachmentAdmin, GmailSyncStateAdmin, ProtectedSenderAdmin, RuleConditionInline

### Community 130 - "save"
Cohesion: 0.22
Nodes (4): gmail(), save(), make(), Service

### Community 131 - "Gmail"
Cohesion: 0.36
Nodes (3): gmail(), use(), Gmail

### Community 132 - "depends_on"
Cohesion: 0.28
Nodes (9): depends_on, depends_on, condition, db, redis, web, condition, condition (+1 more)

### Community 133 - "Installation"
Cohesion: 0.22
Nodes (7): Clone and sync, Install uv, Installation, Option A — Docker (recommended), Option B — uv (For contributors/development only — NOT for production use), Option C — pip, Secrets directory

### Community 134 - "[0.2.0] - 2026-05-13"
Cohesion: 0.22
Nodes (8): [0.1.0] - 2026-05-12, [0.2.0] - 2026-05-13, Added, Added, Changed, Changelog, Fixed, [Unreleased]

### Community 135 - "Disaster Recovery"
Cohesion: 0.22
Nodes (8): Disaster Recovery, Scenario: lost `MEDIA_ROOT` only (database intact), Scenario: lost the database only (files intact), Scenario: lost the whole server (disk died, host destroyed), Scenario: OAuth token lost, corrupted, or revoked, Scenario: your Google account itself is locked, hacked, or deleted, What's explicitly not covered, What you need *before* disaster strikes

### Community 136 - "steps"
Cohesion: 0.22
Nodes (9): needs, runs-on, steps, compose-smoke, playwright, needs, runs-on, steps (+1 more)

### Community 137 - "db"
Cohesion: 0.25
Nodes (8): environment, image, restart, volumes, POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, db

### Community 138 - "volumes"
Cohesion: 0.25
Nodes (8): external, name, volumes, caddy_config, caddy_data, media, pgdata, staticfiles

### Community 139 - "nginx"
Cohesion: 0.25
Nodes (8): command, depends_on, environment, image, ports, restart, volumes, nginx

### Community 140 - "Authentication"
Cohesion: 0.25
Nodes (8): Authentication, How it works, Multiple accounts, Prerequisites, Re-authentication, Reset auth (force fresh token), Token security, Verify authentication

### Community 141 - "Releases"
Cohesion: 0.25
Nodes (6): Cutting a release, Known drift, Releases, Testing the workflow without cutting a real release, Using a prebuilt image instead of building, What happens when you push a tag

### Community 142 - "BackDeezUp"
Cohesion: 0.25
Nodes (8): BackDeezUp, Before you start, Documentation sections, FAQ, How it works, Quick orientation, What gets backed up, Why does this exist?

### Community 143 - "app.js"
Cohesion: 0.33
Nodes (5): live, pane, picks, show(), step()

### Community 144 - "ops.js"
Cohesion: 0.43
Nodes (5): ask(), make(), refresh(), report(), words()

### Community 145 - "task_free_space"
Cohesion: 0.29
Nodes (4): task_free_space(), box(), work(), staff()

### Community 146 - "Call"
Cohesion: 0.29
Nodes (3): Call, run(), call()

### Community 148 - "celerybeat"
Cohesion: 0.29
Nodes (7): build, command, env_file, image, restart, volumes, celerybeat

### Community 149 - "web"
Cohesion: 0.29
Nodes (7): web, build, env_file, image, ports, restart, volumes

### Community 150 - "Makefile reference"
Cohesion: 0.29
Nodes (7): Django, Docker / production, Drive / Photos pipeline, Gmail pipeline, Local dev, Makefile reference, WSL2 / Windows

### Community 151 - "upgrade.sh"
Cohesion: 0.62
Nodes (6): confirm(), log(), note(), run(), upgrade.sh script, usage()

### Community 154 - "services"
Cohesion: 0.33
Nodes (5): command, image, restart, services, redis

### Community 156 - "Authenticate (headless server — no browser on server)"
Cohesion: 0.33
Nodes (6): Authenticate (headless server — no browser on server), Step 0 — Add redirect URI in Google Cloud Console, Step 1 — Expose port 18444 from WSL to Windows (if on WSL2), Step 2 — Run the auth command, Step 3 — Open the URL in your browser, Step 4 — Done

### Community 157 - "First-time deployment"
Cohesion: 0.33
Nodes (6): 1. Clone and configure, 2. Place Google credentials, 3. Build and start, 4. Initialise database and create superuser, 5. Authenticate with Google, First-time deployment

### Community 158 - "Dev Quickstart"
Cohesion: 0.33
Nodes (4): Dev Quickstart, Key URLs, Make targets, Troubleshooting

### Community 159 - "Gmail Pipeline"
Cohesion: 0.33
Nodes (6): Check progress, Discover new messages, Download messages, Gmail Pipeline, Reconcile (sync DB with Gmail reality), Verify backups

### Community 160 - "Drive / Photos Pipeline"
Cohesion: 0.33
Nodes (6): Check progress, Delete from Google (after backup verified), Discover documents, Download, Drive / Photos Pipeline, Full pipeline (discover → download → verify → import)

### Community 161 - "postgres"
Cohesion: 0.33
Nodes (6): POSTGRES_PASSWORD, env, image, options, postgres, services

### Community 162 - "fake_enqueue"
Cohesion: 0.40
Nodes (3): fake_enqueue(), local_cache(), staff_client()

### Community 164 - "environment"
Cohesion: 0.60
Nodes (5): environment, environment, DATABASE_URL, REDIS_URL, environment

### Community 165 - "Database Backup / Restore"
Cohesion: 0.40
Nodes (5): Back up, Database Backup / Restore, Optional weekly auto-backup + pruning, Restore, Tested restore (do this at least once per install)

### Community 166 - "on"
Cohesion: 0.40
Nodes (5): on, pull_request, push, branches, branches

### Community 173 - "listing_controls.js"
Cohesion: 0.83
Nodes (3): buildDropdown(), getParam(), injectControls()

### Community 174 - "Google Cloud setup"
Cohesion: 0.50
Nodes (4): Create OAuth credentials, Enable APIs, Google Cloud setup, OAuth consent screen scopes

## Knowledge Gaps
- **1 isolated node(s):** `backdeezup`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 1416 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **47 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `GmailMessage` connect `GmailMessage` to `django_utils`, `tests_cleanup_pause.py`, `urls.py`, `tests_search.py`, `google_gmail_backup/__init__.py`, `removals.py`, `tests_setup_internals.py`, `is_cleanup_paused`, `tests_export.py`, `google_gmail_backup/tests_labels.py`, `tests_restore.py`, `google_gmail_backup/api.py`, `task_gmail_incremental_sync`, `services_gmail.py`, `apply_rule`, `tests_documents.py`, `io`, `dashboard.py`, `reader.py`, `services_batch.py`, `tests_cleanup_safeguards.py`, `tests_undo_protect.py`, `CleanupAuditLog`, `space.py`, `google_gmail_backup/restore.py`, `core/tasks.py`, `gmail_service`, `apply_protected_sender_rules`, `tests_workspace.py`, `GmailAPITest`, `reader_views.py`, `search.py`, `tests_space.py`, `Command`, `extract_attachments.py`, `core/tests_labels.py`, `tests_analyze_mail_patterns.py`, `GmailProgressAPITest`, `google_gmail_backup/tasks.py`, `GmailSyncState`, `State Machine`, `pytest`, `safe_eml_path`, `IntegrityRun`, `storage.py`, `GmailMessageAdmin`, `htmx_views.py`, `unittest_mock`, `services_rules.py`, `get_authenticated_email`, `analyze_mail_patterns.py`, `google_gmail_backup/models.py`, `google_gmail_backup/admin.py`, `save`, `task_free_space`, `box`?**
  _High betweenness centrality (0.136) - this node is a cross-community bridge._
- **Are the 128 inferred relationships involving `GmailMessage` (e.g. with `sample_gmail_message()` and `items_per_source()`) actually correct?**
  _`GmailMessage` has 128 INFERRED edges - model-reasoned connections that need verification._
- **What connects `backdeezup` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `GmailMessage` be split into smaller, more focused modules?**
  _Cohesion score 0.060515873015873016 - nodes in this community are weakly interconnected._
- **Why does `DriveAsset` connect `DriveAsset` to `django_utils`, `json`, `tests_cleanup_pause.py`, `urls.py`, `google_media_backup/api.py`, `VaultImage`, `tests_setup_internals.py`, `is_cleanup_paused`, `workspace_views.py`, `tests_export.py`, `MediaItem`, `tests_restore.py`, `tests_resumable_download.py`, `RunLog`, `io`, `dashboard.py`, `import_media.py`, `core/tasks.py`, `tests_workspace.py`, `tests_library.py`, `core/tests_labels.py`, `State Machine`, `core/workspace.py`, `API Reference`, `IntegrityRun`, `storage.py`, `DriveAPITest`, `unittest_mock`, `Command`, `[0.2.0] - 2026-05-13`?**
  _High betweenness centrality (0.088) - this node is a cross-community bridge._
- **Are the 70 inferred relationships involving `DriveAsset` (e.g. with `sample_drive_asset()` and `items_per_source()`) actually correct?**
  _`DriveAsset` has 70 INFERRED edges - model-reasoned connections that need verification._
- **Should `django_utils` be split into smaller, more focused modules?**
  _Cohesion score 0.04480874316939891 - nodes in this community are weakly interconnected._