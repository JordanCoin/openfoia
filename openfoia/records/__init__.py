"""Public records adapters for external data sources.

Provides a registry of adapters that can search and fetch
public records from various sources (OpenCorporates, SEC EDGAR, etc.)
and return normalized entities compatible with the OpenFOIA Entity model.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .aleph import AlephAdapter
from .base import DataGovAdapter
from .cia import CIAReadingRoomAdapter
from .ckan import CKANAdapter
from .companies_house import CompaniesHouseAdapter
from .courtlistener import CourtListenerAdapter
from .documentcloud import DocumentCloudAdapter
from .fec import FECAdapter
from .federal_register import FederalRegisterAdapter
from .govinfo import GovInfoAdapter
from .muckrock import MuckRockAdapter
from .nara import NARAAdapter
from .opencorporates import OpenCorporatesAdapter
from .opensanctions import OpenSanctionsAdapter
from .propublica_nonprofit import ProPublicaNonprofitAdapter
from .regulations import RegulationsGovAdapter
from .searxng import WebSearchAdapter
from .sec_edgar import SECEdgarAdapter
from .socrata import SocrataAdapter
from .usaspending import USASpendingAdapter

if TYPE_CHECKING:
    from ..net import EgressPolicy
    from .base import RecordAdapter

# Adapter registry: source name -> adapter class
_REGISTRY: dict[str, type[RecordAdapter]] = {}


def register(name: str, adapter_cls: type[RecordAdapter]) -> None:
    """Register an adapter under the given source name."""
    _REGISTRY[name] = adapter_cls


def get_adapter(
    name: str,
    *,
    egress: EgressPolicy | None = None,
    api_data_gov_key: str | None = None,
    portals: list[str] | None = None,
) -> RecordAdapter:
    """Instantiate and return the adapter for the given source name.

    *egress* routes its requests; None means DIRECT, so CLI callers must pass
    the policy built from config.network or a configured Tor is bypassed.

    *api_data_gov_key* (config ``records.api_data_gov_key``) goes to the
    api.data.gov sources; None leaves them on DEMO_KEY. Over Tor the adapter
    withholds any personal key and uses DEMO_KEY (RecordAdapter._personal_credential).

    *portals* (the CLI's ``--portal``) replaces the configured portal list of a
    source that has one (ckan, socrata); None uses config. ValueError for any
    other source, so a portal choice is never silently ignored.

    Raises KeyError if the source is not registered.
    """
    if name not in _REGISTRY:
        available = ", ".join(sorted(_REGISTRY.keys()))
        raise KeyError(f"Unknown records source '{name}'. Available: {available}")
    cls = _REGISTRY[name]
    if getattr(cls, "takes_portals", False):
        return cls(portals=portals, egress=egress)
    if portals is not None:
        raise ValueError(f"The {name} source has no portal choice (--portal).")
    if issubclass(cls, DataGovAdapter):
        return cls(api_key=api_data_gov_key, egress=egress)
    return cls(egress=egress)


def list_sources() -> list[str]:
    """Return sorted list of registered source names."""
    return sorted(_REGISTRY.keys())


def _auto_register() -> None:
    """Auto-register built-in adapters."""
    register("opencorporates", OpenCorporatesAdapter)
    register("sec", SECEdgarAdapter)
    register("muckrock", MuckRockAdapter)
    register("documentcloud", DocumentCloudAdapter)
    register("usaspending", USASpendingAdapter)
    register("nonprofits", ProPublicaNonprofitAdapter)
    register("govinfo", GovInfoAdapter)
    register("fec", FECAdapter)
    register("regulations", RegulationsGovAdapter)
    register("federalregister", FederalRegisterAdapter)
    register("cia", CIAReadingRoomAdapter)
    register("nara", NARAAdapter)
    register("courtlistener", CourtListenerAdapter)
    register("opensanctions", OpenSanctionsAdapter)
    register("aleph", AlephAdapter)
    register("companieshouse", CompaniesHouseAdapter)
    register("web", WebSearchAdapter)
    register("ckan", CKANAdapter)
    register("socrata", SocrataAdapter)


_auto_register()
