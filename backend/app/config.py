"""Configuration loading for Agent Pager.

Config is read from a YAML file (see config.example.yaml). Individual values can
be overridden by environment variables so secrets never need to live in the file.
The auth token is generated and persisted on first run if not supplied.
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8787


class AuthConfig(BaseModel):
    enabled: bool = True
    token: str | None = None
    token_file: str = "~/.agent-pager/token"


class TmuxConfig(BaseModel):
    session_prefixes: list[str] = Field(default_factory=lambda: ["codex-", "claude-", "shell-"])
    socket_name: str | None = None


class DetectionConfig(BaseModel):
    poll_interval_ms: int = 1000
    quiet_period_ms: int = 750
    capture_lines: int = 150
    idle_after_ms: int = 8000


class LLMConfig(BaseModel):
    enabled: bool = False
    base_url: str = "http://127.0.0.1:11434/v1"
    model: str = "qwen2.5:7b"
    api_key: str | None = None
    timeout_s: float = 30.0


class NtfyConfig(BaseModel):
    """Push notifications via an ntfy server (https://ntfy.sh or self-hosted).

    Off by default. When enabled, a message is POSTed to `{server}/{topic}` each
    time a session enters a new (non-deduped) waiting interaction. The topic name
    is effectively a shared secret on public ntfy.sh — pick an unguessable one.
    """

    enabled: bool = False
    server: str = "https://ntfy.sh"
    topic: str | None = None
    # Bearer token for a protected/self-hosted topic. Never logged.
    token: str | None = None
    # Also notify when an agent (claude/codex) finishes a turn and goes idle
    # awaiting input, not just on explicit prompts/menus. Mirrors the "turn
    # complete" signal Claude Code itself pages on. Only fires for agent
    # sessions; plain shells never trigger it.
    notify_on_idle: bool = True
    # ntfy priority: min | low | default | high | max.
    priority: str = "high"
    # The PWA's externally-reachable base URL (e.g. your Tailscale HTTPS URL).
    # When set, each push deep-links to its session: {app_url}/#/session/<id>.
    app_url: str | None = None
    # Optional static URL opened when tapped, used only when app_url is unset.
    # null = no click action.
    click_url: str | None = None
    timeout_s: float = 10.0


class AuditConfig(BaseModel):
    enabled: bool = True
    file: str = "~/.agent-pager/audit.jsonl"
    retention_days: int = 30


class LoggingConfig(BaseModel):
    level: str = "INFO"
    log_terminal_content: bool = False
    # Optional JSONL that records the terminal window content at each
    # notification, for building detector test cases / analyzer training data.
    # Writes full terminal buffers to disk, so like log_terminal_content it is
    # off by default; set a path to enable.
    notification_log: str | None = None
    # Where the in-app labeler writes its `should_notify` scores (one
    # self-contained JSONL example per line). Read/written only via the labeler.
    notification_labels: str = "~/.agent-pager/notification_labels.jsonl"


class Config(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    tmux: TmuxConfig = Field(default_factory=TmuxConfig)
    detection: DetectionConfig = Field(default_factory=DetectionConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    ntfy: NtfyConfig = Field(default_factory=NtfyConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)


def _expand(path: str) -> Path:
    return Path(os.path.expanduser(path)).expanduser()


def _apply_env_overrides(cfg: Config) -> Config:
    env = os.environ
    if v := env.get("AGENT_PAGER_HOST"):
        cfg.server.host = v
    if v := env.get("AGENT_PAGER_PORT"):
        cfg.server.port = int(v)
    if v := env.get("AGENT_PAGER_TOKEN"):
        cfg.auth.token = v
    if v := env.get("AGENT_PAGER_AUTH_ENABLED"):
        cfg.auth.enabled = v.strip().lower() in {"1", "true", "yes", "on"}
    if v := env.get("AGENT_PAGER_LLM_ENABLED"):
        cfg.llm.enabled = v.strip().lower() in {"1", "true", "yes", "on"}
    if v := env.get("AGENT_PAGER_LLM_BASE_URL"):
        cfg.llm.base_url = v
    if v := env.get("AGENT_PAGER_LLM_MODEL"):
        cfg.llm.model = v
    if v := env.get("AGENT_PAGER_LLM_API_KEY"):
        cfg.llm.api_key = v
    if v := env.get("AGENT_PAGER_TMUX_SOCKET"):
        cfg.tmux.socket_name = v
    if v := env.get("AGENT_PAGER_NTFY_ENABLED"):
        cfg.ntfy.enabled = v.strip().lower() in {"1", "true", "yes", "on"}
    if v := env.get("AGENT_PAGER_NTFY_SERVER"):
        cfg.ntfy.server = v
    if v := env.get("AGENT_PAGER_NTFY_TOPIC"):
        cfg.ntfy.topic = v
    if v := env.get("AGENT_PAGER_NTFY_TOKEN"):
        cfg.ntfy.token = v
    if v := env.get("AGENT_PAGER_NTFY_ON_IDLE"):
        cfg.ntfy.notify_on_idle = v.strip().lower() in {"1", "true", "yes", "on"}
    if v := env.get("AGENT_PAGER_NTFY_PRIORITY"):
        cfg.ntfy.priority = v
    if v := env.get("AGENT_PAGER_NTFY_APP_URL"):
        cfg.ntfy.app_url = v
    if v := env.get("AGENT_PAGER_NTFY_CLICK_URL"):
        cfg.ntfy.click_url = v
    if v := env.get("AGENT_PAGER_NOTIFICATION_LOG"):
        cfg.logging.notification_log = v
    return cfg


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    """Load configuration from YAML (if present) plus environment overrides."""
    if path is None:
        path = os.environ.get("AGENT_PAGER_CONFIG")

    data: dict = {}
    if path:
        p = _expand(str(path))
        if p.exists():
            data = yaml.safe_load(p.read_text()) or {}
    else:
        # Fall back to ./config.yaml if it exists.
        default = Path.cwd() / "config.yaml"
        if default.exists():
            data = yaml.safe_load(default.read_text()) or {}

    cfg = Config.model_validate(data)
    return _apply_env_overrides(cfg)


def ensure_token(cfg: Config) -> str | None:
    """Resolve the auth token, generating and persisting one if needed.

    Returns None when auth is disabled. When enabled and no token is configured,
    a random token is generated and written to the token file with 0600 perms.
    """
    if not cfg.auth.enabled:
        return None
    if cfg.auth.token:
        return cfg.auth.token

    token_path = _expand(cfg.auth.token_file)
    if token_path.exists():
        token = token_path.read_text().strip()
        if token:
            cfg.auth.token = token
            return token

    token = secrets.token_urlsafe(32)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(token + "\n")
    token_path.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600
    cfg.auth.token = token
    return token
