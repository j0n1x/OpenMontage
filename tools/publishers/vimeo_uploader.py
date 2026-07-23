"""Vimeo API uploader — PUBLISH-tier networked publisher.

Uploads a finished render to Vimeo, returning a schema-valid publish_log entry.
Requires a personal access token or OAuth2 token exported as VIMEO_ACCESS_TOKEN.
For archival / festival distribution workflows, Vimeo Pro or higher is recommended
(the free tier has a weekly upload quota of 500 MB).
"""

from __future__ import annotations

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


class VimeoUploader(BaseTool):
    name = "vimeo_uploader"
    version = "0.1.0"
    tier = ToolTier.PUBLISH
    capability = "publish"
    provider = "vimeo"
    stability = ToolStability.EXPERIMENTAL
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.API

    dependencies = ["PyVimeo"]
    install_instructions = (
        "pip install PyVimeo\n"
        "Then export your Vimeo personal access token:\n"
        "  export VIMEO_ACCESS_TOKEN=<your token>\n"
        "Obtain a token at https://developer.vimeo.com/apps/<your_app>/auth"
    )

    agent_skills = []

    capabilities = ["upload_video", "write_publish_log"]
    supports = {
        "local_offline": False,
        "free": False,
        "uploads": True,
    }
    best_for = [
        "uploading finished documentaries or archival films to Vimeo",
        "festival and portfolio distribution with password protection",
        "high-quality streaming without compression artifacts",
    ]
    not_good_for = [
        "uploading when no VIMEO_ACCESS_TOKEN is set (use export_bundle instead)",
        "accounts on the free tier with large files (500 MB/week limit)",
    ]

    input_schema = {
        "type": "object",
        "required": ["video_path", "title"],
        "properties": {
            "video_path": {
                "type": "string",
                "description": "Path to the final rendered video file.",
            },
            "title": {"type": "string", "description": "Video title (max 128 chars)."},
            "description": {"type": "string", "description": "Video description."},
            "tags": {"type": "array", "items": {"type": "string"}},
            "hashtags": {"type": "array", "items": {"type": "string"}},
            "visibility": {
                "type": "string",
                "enum": ["public", "private", "unlisted"],
                "description": "Privacy status. Defaults to 'private'.",
            },
            "password": {
                "type": "string",
                "description": "Password for password-protected videos (visibility ignored if set).",
            },
            "folder_uri": {
                "type": "string",
                "description": "Vimeo folder URI to place the video in (e.g. '/me/projects/123456').",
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
    side_effects = ["uploads video to Vimeo", "consumes Vimeo account upload quota"]
    user_visible_verification = [
        "Open the returned URL (may require login for private videos) and confirm the video uploaded correctly",
    ]

    # ---- Credential helpers ----

    @staticmethod
    def _access_token() -> Optional[str]:
        return os.environ.get("VIMEO_ACCESS_TOKEN")

    def _build_vimeo_client(self):
        """Return an authenticated Vimeo client or raise _ToolConfigError."""
        token = self._access_token()
        if not token:
            raise _ToolConfigError(
                "VIMEO_ACCESS_TOKEN is not set. "
                "Create a personal access token at https://developer.vimeo.com/apps and export it:\n"
                "  export VIMEO_ACCESS_TOKEN=<your token>"
            )
        try:
            import vimeo
        except ImportError as exc:
            raise _ToolConfigError(
                f"Vimeo uploader dependency not installed: {exc}. Run: pip install PyVimeo"
            ) from exc

        return vimeo.VimeoClient(token=token)

    # ---- Execution ----

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        video_path = Path(inputs["video_path"]).expanduser()
        if not video_path.is_file():
            return ToolResult(success=False, error=f"video_path not found: {video_path}")

        try:
            client = self._build_vimeo_client()
        except _ToolConfigError as exc:
            return ToolResult(success=False, error=str(exc))

        title = inputs["title"][:128]
        description = inputs.get("description", "")
        tags = inputs.get("tags") or []
        hashtags = inputs.get("hashtags") or []
        visibility = inputs.get("visibility", "private")
        password = inputs.get("password")
        folder_uri = inputs.get("folder_uri")
        timestamp = inputs.get("timestamp") or datetime.now(timezone.utc).isoformat()

        privacy_settings: dict[str, Any] = {"view": visibility}
        if password:
            privacy_settings = {"view": "password", "password": password}

        all_tags = tags + [h.lstrip("#") for h in hashtags]
        tag_strings = [{"name": t} for t in all_tags[:20]]

        try:
            response = client.upload(
                str(video_path),
                data={
                    "name": title,
                    "description": description,
                    "privacy": privacy_settings,
                    "tags": tag_strings,
                },
            )
        except Exception as exc:
            entry = {
                "platform": "vimeo",
                "status": "failed",
                "timestamp": timestamp,
                "error": str(exc),
            }
            publish_log = {"version": "1.0", "entries": [entry]}
            return ToolResult(
                success=False,
                error=f"Vimeo upload failed: {exc}",
                data={"publish_log": publish_log},
            )

        # response is the Vimeo API URI, e.g. "/videos/123456"
        video_uri: str = response if isinstance(response, str) else response.get("uri", "")
        video_id = video_uri.split("/")[-1] if video_uri else ""
        url = f"https://vimeo.com/{video_id}" if video_id else ""

        if folder_uri and video_uri:
            try:
                client.put(f"{folder_uri}/videos/{video_id}")
            except Exception:
                pass  # folder placement is best-effort

        entry = {
            "platform": "vimeo",
            "status": "published",
            "timestamp": timestamp,
            "metadata_used": {
                "title": title,
                "description": description,
                "hashtags": hashtags,
                "chapters": [],
            },
        }
        if url:
            entry["url"] = url
        if video_id:
            entry["video_id"] = video_id
        if visibility in ("public", "private", "unlisted"):
            entry["visibility"] = visibility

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
