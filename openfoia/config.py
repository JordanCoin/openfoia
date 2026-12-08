"""Configuration management for OpenFOIA.

Supports:
- Local config file (config.json in the data dir: ~/.openfoia/, or the data
  dir on the USB stick in portable mode / with OPENFOIA_DATA_DIR)
- Environment variables (OPENFOIA_*)
- CLI overrides

Secrets (API keys, tokens) can be provided via:
1. Environment variables (recommended for CI/scripts)
2. Config file with underscore prefix (e.g., "_api_key" - not committed)
3. Interactive prompts on first run
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _default_config_path() -> Path:
    """Get config path respecting portable mode and OPENFOIA_DATA_DIR."""
    from .db import get_data_dir  # lazy: keeps config free of db

    return get_data_dir() / "config.json"


def _resolved_data_dir() -> Path:
    from .db import get_data_dir  # lazy: keeps config free of db

    return get_data_dir()


# Keep for backward compat but prefer _default_config_path(). Only a path: it is
# never created, and it is wrong in portable mode.
DEFAULT_CONFIG_PATH = Path.home() / ".openfoia" / "config.json"


def portable_data_dir() -> Path | None:
    """The data dir when it is not ~/.openfoia (portable mode or OPENFOIA_DATA_DIR).

    Mirrors the resolution order of ``db.get_data_dir()`` but creates nothing,
    so it is safe to call before any command runs (``openfoia portable`` must
    not create ~/.openfoia just by starting). None means the default home dir.
    """
    env_dir = os.environ.get("OPENFOIA_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    for base in (Path(__file__).parent.parent, Path.cwd()):
        if (base / ".openfoia-portable").exists():
            return base / "openfoia-data"
    return None


#: Third-party cache locations that default to the home directory: the
#: Hugging Face hub (GLiNER's model), torch hub, matplotlib, and every library
#: that honours XDG_CACHE_HOME (Chromium's and fontconfig's caches among them).
_CACHE_ENV = {
    "HF_HOME": ("cache", "huggingface"),
    "TORCH_HOME": ("cache", "torch"),
    "MPLCONFIGDIR": ("cache", "matplotlib"),
    "XDG_CACHE_HOME": ("cache",),
}


def confine_caches_to_data_dir() -> dict[str, str]:
    """In portable mode, point third-party caches at the data dir, not $HOME.

    "Portable" means a .openfoia-portable marker or OPENFOIA_DATA_DIR (the way
    docs/USB.md, TAILS.md and AIRGAP.md put the data on a stick). A portable
    install promises not to leave files on the host. Optional dependencies do
    not know about that promise: huggingface_hub, torch and friends write
    under the home directory by default. Only variables the user has not set
    are changed, and nothing happens for an ordinary ~/.openfoia install (it
    keeps the caches it already has). Nothing is created here; each library
    creates its own directory when it writes. Returns the variables set.
    """
    base = portable_data_dir()
    if base is None:
        return {}
    applied = {}
    for var, parts in _CACHE_ENV.items():
        if not os.environ.get(var):
            value = str(base.joinpath(*parts))
            os.environ[var] = value
            applied[var] = value
    return applied


@dataclass
class AIConfig:
    """AI/LLM configuration."""

    provider: str = "ollama"  # ollama, anthropic, openai
    model: str = "llama3.2"
    base_url: str | None = None
    api_key: str | None = None
    compact_prompt: str = "auto"  # auto, true, false (env OPENFOIA_AI_COMPACT_PROMPT)
    # Consent to send document text to an LLM that is not on this machine (a
    # cloud API, or Ollama on another host). Off by default; never used in Tor
    # mode. Env OPENFOIA_AI_ALLOW_REMOTE. See pipeline.extract.remote_llm_refusal.
    allow_remote: bool = False

    # For entity extraction
    extraction_temperature: float = 0.1
    extraction_max_tokens: int = 4096


@dataclass
class PDFExtractConfig:
    """PDF text extraction configuration (direct extraction, not OCR)."""

    # Path to a compiled binary that reads a PDF and writes extracted text to stdout.
    # Auto-detected from $PATH if not set. Set to empty string to disable.
    binary_path: str | None = None

    # Environment overrides: OPENFOIA_PDF_EXTRACT_MIN_CHARS,
    # OPENFOIA_PDF_EXTRACT_MIN_CHARS_PER_PAGE, and
    # OPENFOIA_PDF_EXTRACT_MIN_ALPHA_RATIO.
    # Minimum character count to consider extraction successful.
    # Below this threshold, the PDF is likely scanned and needs OCR.
    min_chars_threshold: int = 50

    # Minimum average characters per page and alphabetic/non-whitespace ratio.
    min_chars_per_page_threshold: int = 20
    min_alpha_ratio_threshold: float = 0.20


@dataclass
class OCRConfig:
    """OCR configuration (for scanned documents that have no extractable text)."""

    backend: str = "tesseract"  # tesseract, google, aws

    # Tesseract options
    tesseract_cmd: str | None = None
    tesseract_lang: str = "eng"

    # Google Cloud Vision
    google_credentials_file: str | None = None

    # AWS Textract
    aws_region: str = "us-east-1"
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None


@dataclass
class GatewayConfig:
    """Delivery gateway configuration."""

    # Email
    email_enabled: bool = False
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    from_name: str = "FOIA Requester"
    from_email: str | None = None

    # Fax (Twilio)
    fax_enabled: bool = False
    twilio_account_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_from_number: str | None = None

    # Mail (Lob)
    mail_enabled: bool = False
    lob_api_key: str | None = None
    return_address: dict[str, str] = field(default_factory=dict)


#: Values of ``entities.ner_model``; pipeline.extract.NER_MODELS maps them to models.
NER_MODEL_CHOICES = ("english", "multilingual")


def normalize_ner_model(value: Any, source: str = "entities.ner_model") -> str:
    """A valid ``entities.ner_model`` value; anything else warns and keeps "english"."""
    choice = str(value or "").strip().lower()
    if choice in NER_MODEL_CHOICES:
        return choice
    print(
        f"Warning: {source}={value!r} is not one of {', '.join(NER_MODEL_CHOICES)}; using english",
        file=sys.stderr,
    )
    return "english"


@dataclass
class EntityConfig:
    """Entity extraction configuration."""

    # Built-in entity types (always enabled)
    builtin_types: list[str] = field(
        default_factory=lambda: [
            "PERSON",
            "ORGANIZATION",
            "LOCATION",
            "DATE",
            "MONEY",
            "DOCUMENT_ID",
            "PHONE",
            "EMAIL",
            "ADDRESS",
        ]
    )

    # Custom entity types defined by user
    custom_types: list[dict[str, str]] = field(default_factory=list)

    # Additional prompt instructions for extraction
    extraction_prompt_suffix: str = ""

    # Tier-2 NER model (GLiNER tier), one of NER_MODEL_CHOICES. "english" is
    # urchade/gliner_medium-v2.1 (extra: ner). "multilingual" is
    # fastino/gliner2-multi-v1 (extra: ner-multilingual): more names outside
    # English, about 1 GB more RAM. Env OPENFOIA_NER_MODEL; CLI
    # `analyze extract --ner-model`. See docs/benchmarks/gliner2.md.
    ner_model: str = "english"


@dataclass
class PrivacyConfig:
    """Privacy settings."""

    browser_default: str | None = None  # brave, firefox, safari, tor, etc.
    always_private_mode: bool = True
    auto_redact_pii_in_exports: bool = False
    delete_processed_originals: bool = False


@dataclass
class EncryptionConfig:
    """Database encryption configuration (SQLCipher / AES-256)."""

    # Password for encrypting the database at rest.
    # Can also be set via OPENFOIA_DB_PASSWORD env var.
    password: str | None = None


@dataclass
class ServerConfig:
    """Server configuration."""

    host: str = "127.0.0.1"
    port: int = 0  # 0 = random


@dataclass
class NetworkConfig:
    """Outbound network / Tor egress configuration.

    Governs how CLI commands that touch the network (crossref, records
    lookups, web fetch/archive) build their `openfoia.net.EgressPolicy`.
    See `openfoia/net.py` for what Tor mode does and does not protect.
    """

    # Route egress-aware network calls through Tor. Default OFF — Tor
    # routing is opt-in (Principle 1: data never leaves the machine unless
    # the user explicitly chooses; this extends to *how* it leaves).
    tor: bool = False
    tor_host: str = "127.0.0.1"
    tor_port: int = 9050
    # Unique SOCKS credentials per request -> a fresh Tor circuit each time.
    isolate_streams: bool = True
    # Attempts per idempotent request on 429/503/connect errors; 1 disables retry.
    max_attempts: int = 3


#: The ckan source's portals when config sets none: a small, international set whose
#: CKAN API answered without a key on 2026-12-08. data.gov.uk's API is at
#: ckan.publishing.service.gov.uk (records/ckan.py, KNOWN_PORTALS).
DEFAULT_CKAN_PORTALS = ("data.humdata.org", "open.africa", "data.gov.uk")


@dataclass
class RecordsConfig:
    """Public records adapters (openfoia/records)."""

    # One api.data.gov key for fec, govinfo and regulations. None = shared DEMO_KEY.
    api_data_gov_key: str | None = None
    # The SearXNG instance the `web` source sends queries to. None: the source is
    # skipped. Never defaulted to a public instance: whoever runs it sees every
    # query. Env OPENFOIA_SEARXNG_URL. See openfoia/records/searxng.py.
    searxng_url: str | None = None
    # The user's statement that their own SearXNG on this machine sends its
    # outgoing requests through Tor. Needed before a local instance is used in
    # Tor mode; OpenFOIA cannot check it. Env OPENFOIA_SEARXNG_USES_TOR.
    searxng_uses_tor: bool = False
    # Portals the ckan source sends a search to: "host" or "host/path", at most 10.
    # [] turns the source off. Env OPENFOIA_CKAN_PORTALS (comma-separated).
    ckan_portals: Any = field(default_factory=lambda: list(DEFAULT_CKAN_PORTALS))
    # Socrata portal domains a socrata search is limited to; [] = every portal in the
    # catalog. Either way the query goes to the catalog host, not to the portals.
    # Env OPENFOIA_SOCRATA_DOMAINS (comma-separated).
    socrata_domains: Any = field(default_factory=list)
    # Which Socrata catalog: "us" (api.us.socrata.com) or "eu" (api.eu.socrata.com).
    # Env OPENFOIA_SOCRATA_REGION.
    socrata_region: str = "us"


@dataclass
class OpenFOIAConfig:
    """Main configuration container."""

    ai: AIConfig = field(default_factory=AIConfig)
    pdf_extract: PDFExtractConfig = field(default_factory=PDFExtractConfig)
    ocr: OCRConfig = field(default_factory=OCRConfig)
    gateways: GatewayConfig = field(default_factory=GatewayConfig)
    entities: EntityConfig = field(default_factory=EntityConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    encryption: EncryptionConfig = field(default_factory=EncryptionConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    network: NetworkConfig = field(default_factory=NetworkConfig)
    records: RecordsConfig = field(default_factory=RecordsConfig)

    # Data directory. Resolved by db.get_data_dir() when the config is built, so
    # OPENFOIA_DATA_DIR and portable mode (a .openfoia-portable marker) are
    # honoured: a portable install must never fall back to ~/.openfoia.
    data_dir: Path = field(default_factory=lambda: _resolved_data_dir())


def load_config(
    config_path: Path | str | None = None,
    env_prefix: str = "OPENFOIA_",
) -> OpenFOIAConfig:
    """Load configuration from file and environment.

    Priority (highest to lowest):
    1. Environment variables
    2. Config file
    3. Defaults
    """
    config = OpenFOIAConfig()

    # Load from file
    path = Path(config_path) if config_path else _default_config_path()
    if path.exists():
        try:
            with open(path) as f:
                data = json.load(f)
            config = _merge_config(config, data)
        except (json.JSONDecodeError, OSError) as e:
            print(f"Warning: Failed to load config from {path}: {e}")

    # Override with environment variables
    config = _apply_env_overrides(config, env_prefix)

    # No mkdir here: the resolved data dir was already created (owner-only) by
    # get_data_dir(), and anything else is created where data is written.
    # Creating config.data_dir eagerly used to leave ~/.openfoia on the host in
    # portable mode.
    return config


def _merge_config(config: OpenFOIAConfig, data: dict[str, Any]) -> OpenFOIAConfig:
    """Merge loaded data into config object."""

    if "ai" in data:
        ai = data["ai"]
        config.ai.provider = ai.get("provider", config.ai.provider)
        config.ai.model = ai.get("model") or ai.get(ai.get("provider", ""), {}).get(
            "model", config.ai.model
        )
        config.ai.base_url = ai.get("base_url") or ai.get(ai.get("provider", ""), {}).get(
            "base_url"
        )
        config.ai.api_key = (
            ai.get("api_key")
            or ai.get("_api_key")
            or ai.get(ai.get("provider", ""), {}).get("api_key")
        )
        config.ai.compact_prompt = str(ai.get("compact_prompt", config.ai.compact_prompt)).lower()
        config.ai.allow_remote = ai.get("allow_remote") is True

        # Handle ollama specifically
        if config.ai.provider == "ollama" and "ollama" in ai:
            config.ai.base_url = ai["ollama"].get("base_url", "http://localhost:11434")
            config.ai.model = ai["ollama"].get("model", "llama3.2")

    if "pdf_extract" in data:
        pe = data["pdf_extract"]
        config.pdf_extract.binary_path = pe.get("binary_path", config.pdf_extract.binary_path)
        config.pdf_extract.min_chars_threshold = pe.get(
            "min_chars_threshold", config.pdf_extract.min_chars_threshold
        )
        config.pdf_extract.min_chars_per_page_threshold = pe.get(
            "min_chars_per_page_threshold", config.pdf_extract.min_chars_per_page_threshold
        )
        config.pdf_extract.min_alpha_ratio_threshold = pe.get(
            "min_alpha_ratio_threshold", config.pdf_extract.min_alpha_ratio_threshold
        )

    if "ocr" in data:
        ocr = data["ocr"]
        config.ocr.backend = ocr.get("backend", config.ocr.backend)
        config.ocr.tesseract_cmd = ocr.get("tesseract_cmd")
        config.ocr.google_credentials_file = ocr.get("credentials_file")
        config.ocr.aws_region = ocr.get("region", config.ocr.aws_region)
        config.ocr.aws_access_key_id = ocr.get("access_key_id") or ocr.get("_access_key_id")
        config.ocr.aws_secret_access_key = ocr.get("secret_access_key") or ocr.get(
            "_secret_access_key"
        )

    if "gateways" in data:
        gw = data["gateways"]

        if "email" in gw:
            e = gw["email"]
            config.gateways.email_enabled = True
            config.gateways.smtp_host = e.get("smtp_host", config.gateways.smtp_host)
            config.gateways.smtp_port = e.get("smtp_port", config.gateways.smtp_port)
            config.gateways.smtp_user = e.get("smtp_user")
            config.gateways.smtp_password = e.get("smtp_password") or e.get("_smtp_password")
            config.gateways.from_name = e.get("from_name", config.gateways.from_name)
            config.gateways.from_email = e.get("from_email") or config.gateways.smtp_user

        if "fax" in gw:
            f = gw["fax"]
            config.gateways.fax_enabled = True
            config.gateways.twilio_account_sid = f.get("account_sid") or f.get("_account_sid")
            config.gateways.twilio_auth_token = f.get("auth_token") or f.get("_auth_token")
            config.gateways.twilio_from_number = f.get("from_number")

        if "mail" in gw:
            m = gw["mail"]
            config.gateways.mail_enabled = True
            config.gateways.lob_api_key = m.get("api_key") or m.get("_api_key")
            config.gateways.return_address = m.get("return_address", {})

    if "entities" in data:
        ent = data["entities"]
        config.entities.custom_types = ent.get("custom_types", [])
        config.entities.extraction_prompt_suffix = ent.get("extraction_prompt_suffix", "")
        if "ner_model" in ent:
            config.entities.ner_model = normalize_ner_model(ent["ner_model"])

    if "privacy" in data:
        priv = data["privacy"]
        config.privacy.browser_default = priv.get("browser_default")
        config.privacy.always_private_mode = priv.get("always_private_mode", True)
        config.privacy.auto_redact_pii_in_exports = priv.get("auto_redact_pii_in_exports", False)
        config.privacy.delete_processed_originals = priv.get("delete_processed_originals", False)

    if "encryption" in data:
        enc = data["encryption"]
        config.encryption.password = enc.get("password") or enc.get("_password")

    if "server" in data:
        srv = data["server"]
        config.server.host = srv.get("host", config.server.host)
        config.server.port = srv.get("port", config.server.port)

    if "network" in data:
        net = data["network"]
        config.network.tor = net.get("tor", config.network.tor)
        config.network.tor_host = net.get("tor_host", config.network.tor_host)
        config.network.tor_port = net.get("tor_port", config.network.tor_port)
        config.network.isolate_streams = net.get("isolate_streams", config.network.isolate_streams)
        with contextlib.suppress(TypeError, ValueError):
            config.network.max_attempts = int(net.get("max_attempts", config.network.max_attempts))

    if "records" in data:
        rec = data["records"]
        config.records.api_data_gov_key = rec.get("api_data_gov_key") or rec.get(
            "_api_data_gov_key"
        )
        url = rec.get("searxng_url")
        config.records.searxng_url = (url.strip() or None) if isinstance(url, str) else None
        config.records.searxng_uses_tor = rec.get("searxng_uses_tor") is True
        if "ckan_portals" in rec:
            config.records.ckan_portals = rec["ckan_portals"]
        if "socrata_domains" in rec:
            config.records.socrata_domains = rec["socrata_domains"]
        if "socrata_region" in rec:
            config.records.socrata_region = rec["socrata_region"]

    return config


def _apply_env_overrides(config: OpenFOIAConfig, prefix: str) -> OpenFOIAConfig:
    """Apply environment variable overrides."""

    # AI
    if v := os.environ.get(f"{prefix}AI_PROVIDER"):
        config.ai.provider = v
    if v := os.environ.get(f"{prefix}AI_MODEL"):
        config.ai.model = v
    if v := os.environ.get(f"{prefix}AI_API_KEY"):
        config.ai.api_key = v
    if v := os.environ.get(f"{prefix}AI_BASE_URL"):
        config.ai.base_url = v
    if v := os.environ.get(f"{prefix}AI_COMPACT_PROMPT"):
        config.ai.compact_prompt = v.lower()
    if v := os.environ.get(f"{prefix}AI_ALLOW_REMOTE"):
        config.ai.allow_remote = v.strip().lower() in ("1", "true", "yes", "on")

    # Specific providers
    if v := os.environ.get(f"{prefix}ANTHROPIC_API_KEY"):
        config.ai.provider = "anthropic"
        config.ai.api_key = v
    if v := os.environ.get(f"{prefix}OPENAI_API_KEY"):
        config.ai.provider = "openai"
        config.ai.api_key = v
    if v := os.environ.get(f"{prefix}OLLAMA_BASE_URL"):
        config.ai.provider = "ollama"
        config.ai.base_url = v
    # An explicit "no LLM" beats any provider implied by a key or URL above.
    if os.environ.get(f"{prefix}AI_PROVIDER") == "none":
        config.ai.provider = "none"

    # PDF text extraction
    if v := os.environ.get(f"{prefix}PDF_EXTRACT_BINARY"):
        config.pdf_extract.binary_path = v
    if v := os.environ.get(f"{prefix}PDF_EXTRACT_MIN_CHARS"):
        with contextlib.suppress(ValueError):
            config.pdf_extract.min_chars_threshold = int(v)
    if v := os.environ.get(f"{prefix}PDF_EXTRACT_MIN_CHARS_PER_PAGE"):
        with contextlib.suppress(ValueError):
            config.pdf_extract.min_chars_per_page_threshold = int(v)

    if v := os.environ.get(f"{prefix}PDF_EXTRACT_MIN_ALPHA_RATIO"):
        try:
            ratio = float(v)
            if math.isfinite(ratio):
                config.pdf_extract.min_alpha_ratio_threshold = ratio
        except ValueError:
            pass

    # Entity extraction
    if v := os.environ.get(f"{prefix}NER_MODEL"):
        config.entities.ner_model = normalize_ner_model(v, f"{prefix}NER_MODEL")

    # OCR
    if v := os.environ.get(f"{prefix}OCR_BACKEND"):
        config.ocr.backend = v

    # Gateways
    if v := os.environ.get(f"{prefix}TWILIO_ACCOUNT_SID"):
        config.gateways.fax_enabled = True
        config.gateways.twilio_account_sid = v
    if v := os.environ.get(f"{prefix}TWILIO_AUTH_TOKEN"):
        config.gateways.twilio_auth_token = v
    if v := os.environ.get(f"{prefix}LOB_API_KEY"):
        config.gateways.mail_enabled = True
        config.gateways.lob_api_key = v

    # Encryption
    if v := os.environ.get(f"{prefix}DB_PASSWORD"):
        config.encryption.password = v

    # Data directory (for air-gapped / portable installs)
    if v := os.environ.get(f"{prefix}DATA_DIR"):
        config.data_dir = Path(v)

    # Network / Tor egress
    if v := os.environ.get(f"{prefix}TOR"):
        config.network.tor = v.strip().lower() in ("1", "true", "yes", "on")
    if v := os.environ.get(f"{prefix}TOR_HOST"):
        config.network.tor_host = v
    if v := os.environ.get(f"{prefix}TOR_PORT"):
        try:
            config.network.tor_port = int(v)
        except ValueError:
            print(f"Warning: {prefix}TOR_PORT={v!r} is not a valid integer, ignoring")
    if v := os.environ.get(f"{prefix}NETWORK_MAX_ATTEMPTS"):
        try:
            config.network.max_attempts = int(v)
        except ValueError:
            print(f"Warning: {prefix}NETWORK_MAX_ATTEMPTS={v!r} is not a valid integer, ignoring")

    # Records
    if v := os.environ.get(f"{prefix}API_DATA_GOV_KEY"):
        config.records.api_data_gov_key = v
    if v := os.environ.get(f"{prefix}SEARXNG_URL"):
        config.records.searxng_url = v.strip() or None
    if v := os.environ.get(f"{prefix}SEARXNG_USES_TOR"):
        config.records.searxng_uses_tor = v.strip().lower() in ("1", "true", "yes", "on")
    if v := os.environ.get(f"{prefix}CKAN_PORTALS"):
        config.records.ckan_portals = [p.strip() for p in v.split(",") if p.strip()]
    if v := os.environ.get(f"{prefix}SOCRATA_DOMAINS"):
        config.records.socrata_domains = [d.strip() for d in v.split(",") if d.strip()]
    if v := os.environ.get(f"{prefix}SOCRATA_REGION"):
        config.records.socrata_region = v.strip().lower()

    return config


#: Substrings that mark a config key as secret-bearing.
_SECRET_KEY_MARKERS = (
    "password",
    "api_key",
    "api_data_gov_key",
    "apikey",
    "token",
    "secret",
    "credential",
    "access_key",
    "auth",
)

_REDACTED = "••••••••"


def _is_secret_key(key: str) -> bool:
    normalized = key.lower().lstrip("_")
    return any(marker in normalized for marker in _SECRET_KEY_MARKERS)


def redact_secrets(data: Any) -> Any:
    """Recursively mask secret-bearing values in a config-shaped structure.

    `openfoia config --show` printed the file verbatim, which put the database
    decryption password and every API key into terminal scrollback (and any
    screen share or recording).
    """
    if isinstance(data, dict):
        return {
            key: (_REDACTED if _is_secret_key(key) and value else redact_secrets(value))
            for key, value in data.items()
        }
    if isinstance(data, list):
        return [redact_secrets(item) for item in data]
    return data


def save_config(config: OpenFOIAConfig, config_path: Path | str | None = None) -> None:
    """Save configuration to file (excludes secrets)."""
    path = Path(config_path) if config_path else _default_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    data = {
        "ai": {
            "provider": config.ai.provider,
            "model": config.ai.model,
            "compact_prompt": config.ai.compact_prompt,
            "allow_remote": config.ai.allow_remote,
        },
        "ocr": {
            "backend": config.ocr.backend,
        },
        "pdf_extract": {
            "binary_path": config.pdf_extract.binary_path,
            "min_chars_threshold": config.pdf_extract.min_chars_threshold,
            "min_chars_per_page_threshold": config.pdf_extract.min_chars_per_page_threshold,
            "min_alpha_ratio_threshold": config.pdf_extract.min_alpha_ratio_threshold,
        },
        "entities": {
            "custom_types": config.entities.custom_types,
            "extraction_prompt_suffix": config.entities.extraction_prompt_suffix,
            "ner_model": config.entities.ner_model,
        },
        "privacy": {
            "browser_default": config.privacy.browser_default,
            "always_private_mode": config.privacy.always_private_mode,
            "auto_redact_pii_in_exports": config.privacy.auto_redact_pii_in_exports,
        },
        "server": {
            "host": config.server.host,
            "port": config.server.port,
        },
        "network": {
            "tor": config.network.tor,
            "tor_host": config.network.tor_host,
            "tor_port": config.network.tor_port,
            "isolate_streams": config.network.isolate_streams,
            "max_attempts": config.network.max_attempts,
        },
        # Not secrets. The api.data.gov key is left out, like every other key.
        "records": {
            "searxng_url": config.records.searxng_url,
            "searxng_uses_tor": config.records.searxng_uses_tor,
        },
    }

    # Owner-only: config.json can carry SMTP/Twilio/Lob credentials and, if the
    # user hand-edits it, the database password. Create it 0600 from the start
    # rather than writing world-readable and chmod-ing after.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)

    if os.name != "nt":
        # Tighten a pre-existing looser file; best-effort on odd filesystems.
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
