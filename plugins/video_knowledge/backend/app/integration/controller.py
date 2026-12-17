from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import text

from plugins.video_knowledge.backend.app.domain.enums import JobStatus, SourceType
from plugins.video_knowledge.backend.app.domain.errors import (
    StorageMigrationConflictError,
)
from plugins.video_knowledge.backend.app.infrastructure.db.base import MediaAsset
from plugins.video_knowledge.backend.app.infrastructure.db.session import Database
from plugins.video_knowledge.backend.app.integration.runtime import (
    ManagedVideoKnowledgeRuntime,
)
from plugins.video_knowledge.backend.app.schemas.jobs import (
    JobEventRead,
    JobList,
    JobRead,
)
from plugins.video_knowledge.backend.app.schemas.knowledge import (
    AnalyzeRequest,
    KnowledgeDocumentRead,
)
from plugins.video_knowledge.backend.app.schemas.media import (
    IngestRead,
    LiveSourceCreateRequest,
    LiveSourceRead,
    LiveSourceUpdateRequest,
    LocalSourceIngestRequest,
    MediaDeleteRead,
    MediaPageQuery,
    MediaPageRead,
    MediaRead,
    ProbeRead,
    SourceIngestRequest,
    SourceProbeRequest,
    SourceRead,
)
from plugins.video_knowledge.backend.app.schemas.system import (
    ASRSettingsUpdate,
    CookieSettingsUpdate,
    MessagingQuotaSettings,
    StorageMigrationRequest,
)
from plugins.video_knowledge.backend.app.schemas.transcripts import (
    TranscriptRead,
    TranscriptSearchResult,
    TranscriptSegmentRead,
)
from plugins.video_knowledge.backend.app.schemas.wiki import (
    AutoIngestSetting,
    BackfillSelection,
    WikiLintRequest,
    WikiQuestionRequest,
    WikiReviewRequest,
    WikiRollbackRequest,
    WikiWithdrawalRequest,
)
from plugins.video_knowledge.backend.app.services.asr_service import ASRSettingsService
from plugins.video_knowledge.backend.app.services.cookie_settings_service import (
    CookieSettingsService,
)
from plugins.video_knowledge.backend.app.services.job_service import (
    JobQueryService,
    JobStateMachine,
)
from plugins.video_knowledge.backend.app.services.knowledge_service import (
    KnowledgeService,
)
from plugins.video_knowledge.backend.app.services.live_service import LiveSourceService
from plugins.video_knowledge.backend.app.services.media_service import (
    MediaService,
    SourceService,
    classify_source_type,
    normalize_url,
    resolve_cookie_file_path,
)
from plugins.video_knowledge.backend.app.services.messaging_quota_service import (
    MessagingQuotaSettingsService,
)
from plugins.video_knowledge.backend.app.services.runtime_service import (
    RuntimeReadinessService,
)
from plugins.video_knowledge.backend.app.services.transcript_service import (
    TranscriptService,
)
from plugins.video_knowledge.backend.app.services.wiki_ingestion_service import (
    WikiIngestionService,
)
from plugins.video_knowledge.backend.app.services.wiki_maintenance_service import (
    WikiMaintenanceService,
)
from plugins.video_knowledge.backend.app.services.wiki_query_service import (
    WikiQueryService,
)
from plugins.video_knowledge.backend.app.services.wiki_read_service import (
    WikiReadService,
)
from plugins.video_knowledge.backend.app.services.wiki_storage_service import (
    WikiStorageError,
)
from plugins.video_knowledge.backend.hermes_client.wiki_agent import WikiAgentError
from plugins.video_knowledge.backend.media_adapters import (
    LiveStatus,
    StreamGetAdapter,
    YtDlpAdapter,
)
from plugins.video_knowledge.backend.media_adapters.errors import MediaToolError


@dataclass(frozen=True)
class ControllerResponse:
    body: Any
    status: int = 200


class VideoKnowledgeController:
    """Transport-neutral API used by both Hermes gateway surfaces."""

    def __init__(self, runtime: ManagedVideoKnowledgeRuntime) -> None:
        self.runtime = runtime

    async def dispatch(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        payload: Mapping[str, Any] | None = None,
        actor: str = "hermes",
    ) -> ControllerResponse:
        database, client = await self.runtime.resources()
        method = method.upper()
        parts = [part for part in path.strip("/").split("/") if part]
        query = query or {}
        payload = payload or {}

        if method == "GET" and parts == ["system", "health"]:
            return await self._health(database)
        if method == "GET" and parts == ["system", "asr"]:
            return self._json(
                await ASRSettingsService(database, self.runtime.settings).status()
            )
        if method == "GET" and parts == ["system", "runtime"]:
            return self._json(
                await RuntimeReadinessService(self.runtime.settings).status()
            )
        if method == "GET" and parts == ["system", "cookies"]:
            return self._json(
                await CookieSettingsService(database, self.runtime.settings).status()
            )
        if method == "GET" and parts == ["system", "messaging-quotas"]:
            return self._json(
                await MessagingQuotaSettingsService(
                    database, self.runtime.settings
                ).status()
            )
        if method == "GET" and parts == ["system", "storage"]:
            if self.runtime.storage_manager is None:
                raise RuntimeError("存储迁移服务尚未初始化")
            return self._json(self.runtime.storage_manager.response())
        if method == "PUT" and parts == ["system", "storage"]:
            if self.runtime.storage_manager is None:
                raise RuntimeError("存储迁移服务尚未初始化")
            request = StorageMigrationRequest.model_validate(payload)
            result = await self.runtime.storage_manager.start(request.target_path)
            return ControllerResponse(result.model_dump(mode="json"), 202)
        if (
            method != "GET"
            and self.runtime.storage_manager is not None
            and self.runtime.storage_manager.in_progress
        ):
            raise StorageMigrationConflictError(
                "媒体资产正在迁移，暂时不能创建或修改任务"
            )
        if parts and parts[0] == "wiki":
            return await self._dispatch_wiki(
                database, method, parts[1:], query, payload
            )
        if method == "PUT" and parts == ["system", "asr"]:
            service = ASRSettingsService(database, self.runtime.settings)
            await service.update(ASRSettingsUpdate.model_validate(payload))
            return self._json(await service.status())
        if method == "PUT" and len(parts) == 3 and parts[:2] == ["system", "cookies"]:
            request = CookieSettingsUpdate.model_validate(payload)
            return self._json(
                await CookieSettingsService(database, self.runtime.settings).update(
                    parts[2], request.cookies_file
                )
            )
        if method == "PUT" and parts == ["system", "messaging-quotas"]:
            request = MessagingQuotaSettings.model_validate(payload)
            return self._json(
                await MessagingQuotaSettingsService(
                    database, self.runtime.settings
                ).update(request)
            )
        if (
            method == "POST"
            and len(parts) == 5
            and parts[:3] == ["system", "asr", "models"]
            and parts[4] == "download"
        ):
            service = ASRSettingsService(database, self.runtime.settings)
            await service.model_store.download(parts[3])
            return self._json(await service.status())
        if parts == ["sources"] and method == "GET":
            sources = await SourceService(database).list_sources()
            return self._json([SourceRead.from_orm_source(value) for value in sources])
        if parts == ["sources", "live"] and method == "GET":
            values = await LiveSourceService(database).list()
            return self._json([
                LiveSourceRead.build(source, live_session, job)
                for source, live_session, job in values
            ])
        if parts == ["sources", "live"] and method == "POST":
            defaults = ASRSettingsService(database, self.runtime.settings).defaults()
            request = LiveSourceCreateRequest.model_validate({**defaults, **payload})
            source, job, duplicate = await LiveSourceService(database).create(
                str(request.url), config=request.job_config(), actor=actor
            )
            current = next(
                value
                for value in await LiveSourceService(database).list()
                if value[0].id == source.id
            )
            return ControllerResponse(
                {
                    "source": LiveSourceRead.build(*current).model_dump(mode="json"),
                    "job": JobRead.from_orm_job(job).model_dump(mode="json"),
                    "duplicate": duplicate,
                },
                201,
            )
        if len(parts) == 2 and parts[0] == "sources" and method == "PATCH":
            request = LiveSourceUpdateRequest.model_validate(payload)
            await LiveSourceService(database).update(
                parts[1],
                enabled=request.enabled,
                config_updates=request.config_updates(),
                actor=actor,
            )
            current = next(
                value
                for value in await LiveSourceService(database).list()
                if value[0].id == parts[1]
            )
            return self._json(LiveSourceRead.build(*current))
        if (
            len(parts) == 3
            and parts[0] == "sources"
            and parts[2] == "check-live"
            and method == "POST"
        ):
            job = await LiveSourceService(database).check_now(parts[1], actor=actor)
            return self._json(JobRead.from_orm_job(job))
        if parts == ["sources", "probe"] and method == "POST":
            probe_request = SourceProbeRequest.model_validate(payload)
            url, platform = normalize_url(str(probe_request.url))
            settings = self.runtime.settings
            cookies_file = (
                resolve_cookie_file_path(probe_request.cookies_file)
                if probe_request.cookies_file
                else await CookieSettingsService(database, settings).resolve(platform)
            )
            if classify_source_type(url, platform) == SourceType.LIVE:
                try:
                    live_status = await StreamGetAdapter(
                        proxy=settings.download_proxy
                    ).resolve(url, platform)
                except MediaToolError:
                    live_status = LiveStatus(platform=platform, is_live=False)
                return self._json(
                    ProbeRead.from_live(url, live_status, platform=platform)
                )
            probe = await YtDlpAdapter().probe(
                url,
                cookies_file=cookies_file,
                proxy=settings.download_proxy,
            )
            result = ProbeRead.from_probe(probe)
            if probe.is_live:
                result.source_type = SourceType.LIVE.value
            return self._json(result)
        if parts == ["sources", "ingest"] and method == "POST":
            defaults = ASRSettingsService(database, self.runtime.settings).defaults()
            ingest_request = SourceIngestRequest.model_validate({**defaults, **payload})
            _canonical, platform = normalize_url(str(ingest_request.url))
            cookies_file = (
                resolve_cookie_file_path(ingest_request.cookies_file)
                if ingest_request.cookies_file
                else await CookieSettingsService(
                    database, self.runtime.settings
                ).resolve(platform)
            )
            source, job, media, duplicate = await SourceService(database).ingest(
                str(ingest_request.url),
                max_height=ingest_request.max_height,
                subtitle_languages=ingest_request.subtitle_languages,
                asr_options={
                    "asr_enabled": ingest_request.asr_enabled,
                    "asr_model": ingest_request.asr_model,
                    "asr_device": ingest_request.asr_device,
                    "asr_compute_type": ingest_request.asr_compute_type,
                    "asr_language": ingest_request.asr_language,
                    "asr_vad_filter": ingest_request.asr_vad_filter,
                    "asr_word_timestamps": ingest_request.asr_word_timestamps,
                    "auto_analyze": ingest_request.auto_analyze,
                    "analysis_provider": ingest_request.analysis_provider,
                    "analysis_model": ingest_request.analysis_model,
                    "cookies_file": str(cookies_file) if cookies_file else None,
                },
                actor=actor,
            )
            assets: list[MediaAsset] = []
            if media is not None:
                _media, assets = await self._media(database).get_media(media.id)
            return self._json(
                IngestRead.build(source, job, media, assets, duplicate),
                status=201,
            )
        if parts == ["sources", "local"] and method == "POST":
            defaults = ASRSettingsService(database, self.runtime.settings).defaults()
            ingest_request = LocalSourceIngestRequest.model_validate({
                **defaults,
                **payload,
            })
            source, job, media, duplicate = await SourceService(database).ingest_local(
                ingest_request.path,
                title=ingest_request.title,
                author=ingest_request.author,
                asr_options={
                    "asr_enabled": ingest_request.asr_enabled,
                    "asr_model": ingest_request.asr_model,
                    "asr_device": ingest_request.asr_device,
                    "asr_compute_type": ingest_request.asr_compute_type,
                    "asr_language": ingest_request.asr_language,
                    "asr_vad_filter": ingest_request.asr_vad_filter,
                    "asr_word_timestamps": ingest_request.asr_word_timestamps,
                    "auto_analyze": ingest_request.auto_analyze,
                    "analysis_provider": ingest_request.analysis_provider,
                    "analysis_model": ingest_request.analysis_model,
                },
                actor=actor,
            )
            assets: list[MediaAsset] = []
            if media is not None:
                _media, assets = await self._media(database).get_media(media.id)
            return self._json(
                IngestRead.build(source, job, media, assets, duplicate),
                status=201,
            )
        if parts == ["jobs"] and method == "GET":
            limit = min(max(int(query.get("limit", "50")), 1), 100)
            statuses = self._statuses(query.get("status"))
            today_scope = query.get("scope") == "today"
            jobs = await JobQueryService(database).list_jobs(
                statuses=statuses,
                created_since=self._beijing_today_start() if today_scope else None,
                include_active_live=today_scope,
                cursor=query.get("cursor"),
                limit=limit + 1,
            )
            visible = jobs[:limit]
            return self._json(
                JobList(
                    items=[JobRead.from_orm_job(job) for job in visible],
                    next_cursor=visible[-1].id
                    if len(jobs) > limit and visible
                    else None,
                )
            )
        if len(parts) == 2 and parts[0] == "jobs" and method == "GET":
            return self._json(
                JobRead.from_orm_job(await JobQueryService(database).get(parts[1]))
            )
        if (
            len(parts) == 3
            and parts[0] == "jobs"
            and parts[2] == "events"
            and method == "GET"
        ):
            events = await JobQueryService(database).events(
                parts[1], after_id=query.get("after_id")
            )
            return self._json([JobEventRead.from_orm_event(event) for event in events])
        if len(parts) == 3 and parts[0] == "jobs" and method == "POST":
            machine = JobStateMachine(database)
            job = await JobQueryService(database).get(parts[1])
            if job.type == "RECORD_LIVE" and parts[2] == "cancel":
                return self._json(
                    JobRead.from_orm_job(
                        await LiveSourceService(database).cancel_monitor(
                            job.id, actor=actor
                        )
                    )
                )
            if job.type == "RECORD_LIVE" and parts[2] == "retry":
                return self._json(
                    JobRead.from_orm_job(
                        await LiveSourceService(database).retry_monitor(
                            job.id, actor=actor
                        )
                    )
                )
            operations = {
                "cancel": machine.request_cancel,
                "retry": machine.retry,
                "pause": machine.pause,
                "resume": machine.resume,
            }
            operation = operations.get(parts[2])
            if operation is not None:
                return self._json(
                    JobRead.from_orm_job(await operation(parts[1], actor=actor))
                )
        if parts == ["media", "filters"] and method == "GET":
            return self._json(await self._media(database).media_filter_options())
        if parts == ["media", "page"] and method == "GET":
            params = MediaPageQuery.model_validate(query)
            rows, total, page = await self._media(database).media_page(
                **params.model_dump()
            )
            return self._json(
                MediaPageRead(
                    items=[MediaRead.from_orm_media(*row) for row in rows],
                    total=total,
                    page=page,
                    page_size=params.page_size,
                )
            )
        if parts == ["media"] and method == "GET":
            media_values = await self._media(database).list_media()
            return self._json([
                MediaRead.from_orm_media(item, assets) for item, assets in media_values
            ])
        if len(parts) == 2 and parts[0] == "media" and method == "GET":
            item, assets = await self._media(database).get_media(parts[1])
            return self._json(MediaRead.from_orm_media(item, assets))
        if len(parts) == 2 and parts[0] == "media" and method == "DELETE":
            asset_count, deleted_bytes, source_deleted = await self._media(
                database
            ).delete_media(parts[1])
            return self._json(
                MediaDeleteRead(
                    media_id=parts[1],
                    deleted_asset_count=asset_count,
                    deleted_bytes=deleted_bytes,
                    source_deleted=source_deleted,
                )
            )
        if (
            len(parts) == 3
            and parts[0] == "media"
            and parts[2] == "playback"
            and method == "GET"
        ):
            _item, assets = await self._media(database).get_media(parts[1])
            path = self._transcripts(database).resolve_media_video(parts[1], assets)
            video_asset = next(asset for asset in assets if asset.kind == "VIDEO")
            return ControllerResponse({
                "path": str(path),
                "mime_type": video_asset.mime_type or "application/octet-stream",
            })
        if len(parts) == 3 and parts[0] == "media" and parts[2] == "transcript":
            if method == "GET":
                result = await self._transcripts(database).latest(parts[1])
                if result is None:
                    from plugins.video_knowledge.backend.app.domain.errors import (
                        TranscriptNotFoundError,
                    )

                    raise TranscriptNotFoundError("该媒体尚未生成 Transcript")
                transcript, segments = result
                return self._json(TranscriptRead.build(transcript, segments))
            if method == "POST":
                job = await self._media(database).queue_transcript(
                    parts[1],
                    asr_options=ASRSettingsService(
                        database, self.runtime.settings
                    ).defaults(),
                    actor=actor,
                )
                return self._json(JobRead.from_orm_job(job), status=201)
        if len(parts) == 3 and parts[0] == "media" and parts[2] == "knowledge":
            documents = await self._knowledge(database, client).latest_documents(
                parts[1]
            )
            return self._json([
                KnowledgeDocumentRead.from_orm_document(item) for item in documents
            ])
        if len(parts) == 3 and parts[0] == "media" and parts[2] == "analyze":
            analyze_request = AnalyzeRequest.model_validate(payload)
            job = await self._knowledge(database, client).queue_analysis(
                parts[1],
                force=analyze_request.force,
                analysis_provider=analyze_request.analysis_provider,
                analysis_model=analyze_request.analysis_model,
                actor=actor,
            )
            return self._json(JobRead.from_orm_job(job), status=201)
        if parts == ["search"] and method == "GET":
            phrase = query.get("q", "").strip()
            if not phrase:
                raise ValidationError.from_exception_data("SearchRequest", [])
            limit = min(max(int(query.get("limit", "50")), 1), 100)
            results = await self._transcripts(database).search(
                phrase,
                media_id=query.get("media_id"),
                limit=limit,
            )
            return self._json([
                TranscriptSearchResult(
                    media_id=media_id,
                    segment=TranscriptSegmentRead.from_orm_segment(segment),
                )
                for segment, media_id in results
            ])
        return ControllerResponse(
            {
                "error": {
                    "code": "NOT_FOUND",
                    "message": "Video Knowledge route not found",
                }
            },
            404,
        )

    async def _dispatch_wiki(
        self,
        database: Database,
        method: str,
        parts: list[str],
        query: Mapping[str, str],
        payload: Mapping[str, Any],
    ) -> ControllerResponse:
        storage_root = self.runtime.settings.storage_root
        reader = WikiReadService(database, storage_root)
        service = WikiIngestionService(database, storage_root)
        query_service = WikiQueryService(database, storage_root)
        maintenance = WikiMaintenanceService(database, storage_root)
        if method == "GET" and parts == ["lint", "structure"]:
            return self._json(await maintenance.structural_lint())
        if method == "POST" and parts == ["lint", "semantic"]:
            from plugins.video_knowledge.backend.hermes_client.wiki_lint import (
                WikiLintAdapter,
            )

            request = WikiLintRequest.model_validate(payload)
            try:
                return self._json(
                    await WikiLintAdapter(maintenance.storage).run(request.focus)
                )
            except WikiAgentError as exc:
                return ControllerResponse(
                    {"error": {"code": "WIKI_LINT_FAILED", "message": str(exc)}}, 503
                )
        if method == "GET" and parts == ["maintenance", "schema", "preview"]:
            return self._json(await maintenance.schema_preview())
        if method == "POST" and parts == ["maintenance", "index", "repair"]:
            try:
                return self._json(await maintenance.repair_index())
            except WikiStorageError as exc:
                return ControllerResponse(
                    {"error": {"code": "CONFLICT", "message": str(exc)}}, 409
                )
        if (
            method == "GET"
            and len(parts) == 3
            and parts[0] == "pages"
            and parts[2] == "history"
        ):
            return self._json(await maintenance.history(parts[1]))
        if (
            method == "GET"
            and len(parts) == 3
            and parts[0] == "pages"
            and parts[2] == "diff"
        ):
            revision = int(query["revision"]) if "revision" in query else None
            return self._json(await maintenance.diff(parts[1], revision))
        if (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "pages"
            and parts[2] == "rollback"
        ):
            request = WikiRollbackRequest.model_validate(payload)
            try:
                return self._json(
                    await maintenance.rollback(parts[1], request.revision)
                )
            except WikiStorageError as exc:
                return ControllerResponse(
                    {"error": {"code": "CONFLICT", "message": str(exc)}}, 409
                )
        if (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "pages"
            and parts[2] == "repair-links"
        ):
            try:
                return self._json(await maintenance.repair_broken_links(parts[1]))
            except WikiStorageError as exc:
                return ControllerResponse(
                    {"error": {"code": "CONFLICT", "message": str(exc)}}, 409
                )
        if (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "pages"
            and parts[2] == "review"
        ):
            request = WikiReviewRequest.model_validate(payload)
            try:
                return self._json(
                    await maintenance.apply_review(
                        parts[1],
                        request.expected_revision,
                        request.body,
                        request.lint_run_id,
                    )
                )
            except WikiStorageError as exc:
                return ControllerResponse(
                    {"error": {"code": "CONFLICT", "message": str(exc)}}, 409
                )
        if (
            method == "POST"
            and len(parts) == 4
            and parts[0] == "sources"
            and parts[3] == "withdraw"
        ):
            request = WikiWithdrawalRequest.model_validate(payload)
            try:
                return self._json(
                    await maintenance.withdraw(parts[1], parts[2], request.reason)
                )
            except WikiStorageError as exc:
                return ControllerResponse(
                    {"error": {"code": "CONFLICT", "message": str(exc)}}, 409
                )
        if method == "POST" and parts == ["query"]:
            request = WikiQuestionRequest.model_validate(payload)
            try:
                return self._json(await query_service.ask(request.question))
            except WikiStorageError as exc:
                return ControllerResponse(
                    {"error": {"code": "CONFLICT", "message": str(exc)}}, 409
                )
            except WikiAgentError as exc:
                return ControllerResponse(
                    {"error": {"code": "WIKI_QUERY_FAILED", "message": str(exc)}}, 503
                )
        if (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "query"
            and parts[2] == "save"
        ):
            try:
                return self._json(await query_service.save(parts[1]))
            except WikiStorageError as exc:
                return ControllerResponse(
                    {"error": {"code": "CONFLICT", "message": str(exc)}}, 409
                )
        if method == "GET" and parts == ["pages"]:
            return self._json(
                await reader.catalog(query.get("page_type"), query.get("tag"))
            )
        if method == "GET" and len(parts) == 2 and parts[0] == "pages":
            page = await reader.page(parts[1])
            return self._json(page) if page is not None else self._wiki_missing("page")
        if (
            method == "GET"
            and len(parts) == 4
            and parts[0] == "pages"
            and parts[2] == "citations"
        ):
            try:
                return self._json(await reader.citation(parts[1], parts[3]))
            except (WikiStorageError, FileNotFoundError):
                return self._wiki_missing("citation")
        if method == "GET" and len(parts) == 3 and parts[0] == "sources":
            try:
                return self._json(reader.source(parts[1], parts[2]))
            except (WikiStorageError, FileNotFoundError):
                return self._wiki_missing("source")
        if method == "GET" and parts == ["search"]:
            phrase = query.get("q", "")
            if len(phrase) > 200:
                return ControllerResponse(
                    {
                        "error": {
                            "code": "VALIDATION_ERROR",
                            "message": "Search query is too long",
                        }
                    },
                    422,
                )
            return self._json(
                await reader.search(phrase, query.get("page_type"), query.get("tag"))
            )
        if method == "POST" and parts == ["search", "rebuild"]:
            return self._json(await reader.rebuild())
        if method == "GET" and parts == ["settings"]:
            return self._json(await service.settings())
        if method == "PUT" and parts == ["settings"]:
            request = AutoIngestSetting.model_validate(payload)
            return self._json(await service.set_auto_ingest(request.auto_ingest))
        if method == "GET" and parts == ["ingestions"]:
            return self._json(
                await service.list_ingestions(
                    query.get("media_id"), query.get("status")
                )
            )
        if (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "media"
            and parts[2] == "ingest"
        ):
            try:
                ingestion = await service.enqueue(parts[1])
            except ValueError as exc:
                return ControllerResponse(
                    {"error": {"code": "CONFLICT", "message": str(exc)}}, 409
                )
            return self._json({
                "ingestion_id": ingestion.id,
                "job_id": ingestion.job_id,
            })
        if method == "POST" and parts == ["backfill", "preview"]:
            request = BackfillSelection.model_validate(payload)
            return self._json(await service.preview(request.media_ids))
        if method == "POST" and parts == ["backfill"]:
            request = BackfillSelection.model_validate(payload)
            return self._json(await service.submit_backfill(request.media_ids))
        if method == "POST" and parts == ["fusion", "backfill"]:
            request = BackfillSelection.model_validate(payload)
            return self._json(await service.backfill_fusion(request.media_ids))
        if method == "POST" and parts == ["fusion", "recompile"]:
            request = BackfillSelection.model_validate(payload)
            return self._json(await service.recompile_fusion(request.media_ids))
        if (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "backfill"
            and parts[2] == "cancel"
        ):
            return self._json(await service.cancel_backfill(parts[1]))
        return self._wiki_missing("route")

    @staticmethod
    def _wiki_missing(resource: str) -> ControllerResponse:
        return ControllerResponse(
            {
                "error": {
                    "code": "NOT_FOUND",
                    "message": f"Wiki {resource} is unavailable",
                }
            },
            404,
        )

    async def _health(self, database: Database) -> ControllerResponse:
        database_status = "ok"
        try:
            async with database.session() as session:
                await session.execute(text("SELECT 1"))
        except Exception:
            database_status = "error"
        worker_status = self.runtime.supervisor.status
        status = (
            "ok"
            if database_status == "ok" and worker_status == "running"
            else "degraded"
        )
        return ControllerResponse({
            "status": status,
            "service": "video-knowledge-collector",
            "version": self.runtime.settings.version,
            "timestamp": datetime.now(UTC).isoformat(),
            "components": {
                "database": {"status": database_status},
                "worker": {"status": worker_status},
            },
        })

    def _media(self, database: Database) -> MediaService:
        return MediaService(database, self.runtime.settings.storage_root)

    def _transcripts(self, database: Database) -> TranscriptService:
        return TranscriptService(database, self.runtime.settings.storage_root)

    def _knowledge(self, database: Database, client: Any) -> KnowledgeService:
        settings = self.runtime.settings
        return KnowledgeService(
            database,
            client,
            prompt_version=settings.analysis_prompt_version,
            chunk_characters=settings.analysis_chunk_characters,
            max_chunk_segments=settings.analysis_max_chunk_segments,
            structured_attempts=settings.analysis_structured_attempts,
        )

    @staticmethod
    def _statuses(value: str | None) -> list[JobStatus] | None:
        if not value:
            return None
        return [JobStatus(item.strip()) for item in value.split(",") if item.strip()]

    @staticmethod
    def _beijing_today_start() -> datetime:
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        return now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)

    @staticmethod
    def _json(value: Any, *, status: int = 200) -> ControllerResponse:
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json")
        elif isinstance(value, list):
            value = [
                item.model_dump(mode="json") if hasattr(item, "model_dump") else item
                for item in value
            ]
        return ControllerResponse(value, status)
