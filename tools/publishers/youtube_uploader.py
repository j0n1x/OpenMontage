"""YouTube Data API v3 uploader — PUBLISH-tier networked publisher.

Uploads a finished render to YouTube as a private video by default,
returning a schema-valid publish_log entry. Requires OAuth2 client
credentials stored in the path pointed to by YOUTUBE_CLIENT_SECRETS_FILE.

Credentials are never stored by this tool. The OAuth flow must be completed
out-of-band before calling this tool; the resulting token file is expected
at the path pointed to by YOUTUBE_TOKEN_FILE (defaults to
~/.config/openmontage/youtube_token.json).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from tools.base_tool import (
    BaseTool,
    Determinism,
    ExecutionMode,
    ResourceProfile,
    ToolResult,
    ToolRuntime,
    ToolStability,
    ToolTier,
)


class YouTubeUploader(BaseTool):
    name = "youtube_uploader"
    version = "0.1.0"
    tier = ToolTier.PUBLISH
    capability = "publish"
    provider = "youtube"
    stability = ToolStability.EXPERIMENTAL
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.API

    dependencies = ["google-api-python-client", "google-auth-oauthlib", "google-auth-httplib2"]
    install_instructions = (
        "pip install google-api-python-client google-auth-oauthlib google-auth-httplib2\n"
        "Then complete the OAuth2 flow:\n"
        "  python -m tools.publishers._youtube_auth --secrets $YOUTUBE_CLIENT_SECRETS_FILE"
    )

    agent_skills = []

    capabilities = ["upload_video", "write_publish_log"]
    supports = {
        "local_offline": False,
        "free": True,
        "uploads": True,
    }
    best_for = [
        "uploading a finished render directly to YouTube",
        "setting visibility, title, description, tags, and chapters in one call",
    ]
    not_good_for = [
        "uploading when no OAuth2 credentials are configured (use export_bundle instead)",
        "managing playlists, thumbnails, or monetization settings",
    ]

    input_schema = {
        "type": "object",
        "required": ["video_path", "title"],
        "properties": {
            "video_path": {
                "type": "string",
                "description": "Path to the final rendered video file.",
            },
            "title": {"type": "string", "description": "Video title (max 100 chars)."},
            "description": {"type": "string", "description": "Video description (max 5000 chars)."},
            "tags": {"type": "array", "items": {"type": "string"}},
            "hashtags": {"type": "array", "items": {"type": "string"}},
            "chapters": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Chapter markers; appended to description in YouTube format.",
            },
            "visibility": {
                "type": "string",
                "enum": ["public", "private", "unlisted"],
                "description": "Privacy status. Defaults to 'private' — always safe for first upload.",
            },
            "category_id": {
                "type": "string",
                "description": "YouTube category ID (default '22' = People & Blogs).",
            },
            "thumbnail_path": {
                "type": "string",
                "description": "Path to a thumbnail image to upload (optional).",
            },
            "timestamp": {
                "type": "string",
                "description": "Override ISO-8601 timestamp (for testing).",
            },
        },
    }
    output_schema = {
        "type": "object",
        "properties": {
            "publish_log": {"type": "object"},
            "video_id": {"type": "string"},
            "url": {"type": "string"},
        },
    }

    resource_profile = ResourceProfile(
        cpu_cores=1, ram_mb=256, vram_mb=0, disk_mb=0, network_required=True
    )
    side_effects = ["uploads video to YouTube", "may consume YouTube API quota"]
    user_visible_verification = [
        "Open the returned URL and confirm the video is present with the correct title and description",
    ]

    # ---- Credential helpers ----

    @staticmethod
    def _secrets_path() -> Optional[Path]:
        env = os.environ.get("YOUTUBE_CLIENT_SECRETS_FILE")
        return Path(env).expanduser() if env else None

    @staticmethod
    def _token_path() -> Path:
        env = os.environ.get("YOUTUBE_TOKEN_FILE")
        if env:
            return Path(env).expanduser()
        return Path.home() / ".config" / "openmontage" / "youtube_token.json"

    def _build_youtube_client(self):
        """Return an authenticated YouTube API client or raise ToolConfigError."""
        secrets = self._secrets_path()
        if not secrets or not secrets.is_file():
            raise _ToolConfigError(
                "YOUTUBE_CLIENT_SECRETS_FILE is not set or does not exist. "
                "Create OAuth2 credentials in the Google Cloud Console and export the path. "
                "Then run: python -m tools.publishers._youtube_auth --secrets <path>"
            )

        try:
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise _ToolConfigError(
                f"YouTube uploader dependencies not installed: {exc}. "
                "Run: pip install google-api-python-client google-auth-oauthlib google-auth-httplib2"
            ) from exc

        token_path = self._token_path()
        creds: Optional[Credentials] = None

        if token_path.is_file():
            creds = Credentials.from_authorized_user_file(
                str(token_path),
                scopes=["https://www.googleapis.com/auth/youtube.upload"],
            )

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                from google.auth.transport.requests import Request
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(
                    str(secrets),
                    scopes=["https://www.googleapis.com/auth/youtube.upload"],
                )
                creds = flow.run_local_server(port=0)
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(creds.to_json(), encoding="utf-8")

        return build("youtube", "v3", credentials=creds)

    # ---- Chapter formatting ----

    @staticmethod
    def _format_chapter_time(seconds: float) -> str:
        seconds = int(round(seconds))
        h, rem = divmod(seconds, 3600)
        m, s = divmod(rem, 60)
        if h:
            return f"{h}:{m:02d}:{s:02d}"
        return f"{m}:{s:02d}"

    def _build_description_with_chapters(self, description: str, chapters: list[dict]) -> str:
        if not chapters:
            return description
        lines = []
        for ch in chapters:
            label = ch.get("title") or ch.get("label") or ""
            ts_key = "start_seconds" if "start_seconds" in ch else "time_seconds"
            ts = self._format_chapter_time(ch.get(ts_key, ch.get("time", 0)))
            lines.append(f"{ts} {label}".strip())
        chapter_block = "\n".join(lines)
        return f"{description}\n\n{chapter_block}" if description else chapter_block

    # ---- Execution ----

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        video_path = Path(inputs["video_path"]).expanduser()
        if not video_path.is_file():
            return ToolResult(success=False, error=f"video_path not found: {video_path}")

        try:
            youtube = self._build_youtube_client()
        except _ToolConfigError as exc:
            return ToolResult(success=False, error=str(exc))

        title = inputs["title"][:100]
        raw_desc = inputs.get("description", "")
        chapters = inputs.get("chapters") or []
        description = self._build_description_with_chapters(raw_desc, chapters)[:5000]
        tags = inputs.get("tags") or []
        hashtags = inputs.get("hashtags") or []
        visibility = inputs.get("visibility", "private")
        category_id = inputs.get("category_id", "22")
        timestamp = inputs.get("timestamp") or datetime.now(timezone.utc).isoformat()

        full_tags = tags + [h.lstrip("#") for h in hashtags]

        body = {
            "snippet": {
                "title": title,
                "description": description,
                "tags": full_tags,
                "categoryId": category_id,
            },
            "status": {"privacyStatus": visibility},
        }

        try:
            from googleapiclient.http import MediaFileUpload

            media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True)
            request = youtube.videos().insert(
                part="snippet,status",
                body=body,
                media_body=media,
            )

            response = None
            while response is None:
                _, response = request.next_chunk()

            video_id: str = response["id"]
            url = f"https://www.youtube.com/watch?v={video_id}"

        except Exception as exc:  # network/quota failures
            entry = {
                "platform": "youtube",
                "status": "failed",
                "timestamp": timestamp,
                "error": str(exc),
            }
            publish_log = {"version": "1.0", "entries": [entry]}
            return ToolResult(
                success=False,
                error=f"YouTube upload failed: {exc}",
                data={"publish_log": publish_log},
            )

        # Thumbnail upload (best-effort — failure does not abort the log)
        thumb_path = inputs.get("thumbnail_path")
        if thumb_path and Path(thumb_path).expanduser().is_file():
            try:
                from googleapiclient.http import MediaFileUpload as MFU

                youtube.thumbnails().set(
                    videoId=video_id,
                    media_body=MFU(str(Path(thumb_path).expanduser())),
                ).execute()
            except Exception:
                pass

        entry = {
            "platform": "youtube",
            "status": "published",
            "url": url,
            "video_id": video_id,
            "visibility": visibility,
            "timestamp": timestamp,
            "metadata_used": {
                "title": title,
                "description": description,
                "hashtags": hashtags,
                "chapters": chapters,
            },
        }
        publish_log = {"version": "1.0", "entries": [entry]}

        try:
            from schemas.artifacts import validate_artifact

            validate_artifact("publish_log", publish_log)
        except Exception as exc:
            return ToolResult(success=False, error=f"publish_log schema validation failed: {exc}")

        return ToolResult(
            success=True,
            data={
                "publish_log": publish_log,
                "video_id": video_id,
                "url": url,
            },
        )


class _ToolConfigError(Exception):
    """Raised when credentials are missing or dependencies are not installed."""
