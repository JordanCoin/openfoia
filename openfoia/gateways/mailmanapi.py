"""Physical mail gateway using MailmanAPI, without an account or an API key.

The Lob gateway needs a Lob account and mails at once. This one makes a free
draft at MailmanAPI (https://mailmanapi.com/developers) and returns a private
link. The requester opens it, checks the letter, and approves and pays there
by card. Nothing is printed, mailed or charged before that, so send() answers
PENDING with the link, never SENT.

Calls go through openfoia.net.egress_client, so the user's egress policy
applies as for Lob: Tor or nothing in Tor mode. Tor hides your IP address from
MailmanAPI; the letter, the return address and the card you pay with still
identify you to it, and the letter identifies you to the agency.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ..net import EgressPolicy, TorUnavailableError
from .base import DeliveryPayload, DeliveryResult, DeliveryStatus
from .http import GatewayAPIError, api_request, tor_unavailable_message
from .mail import LobMailGateway

logger = logging.getLogger(__name__)

MAIL_API = "https://mailmanapi.com/v1/mail"
PROVIDER = "MailmanAPI"

#: USPS service -> (price of one page, each further page) in cents, read 2026-12-25.
#: An estimate only: the draft carries the exact price.
SERVICES = {
    "first_class": (167, 12),
    "certified": (980, 13),
    "certified_err": (1316, 13),
}

_MAILED = ("mailed", "in_transit")
_DELIVERED = ("delivered", "receipt_ready")
_ENDED = ("canceled", "failed", "returned", "refunded")


def _split_reference(reference: str) -> tuple[str, str]:
    """The letter id and its private token, from the mail_url that send() returned."""
    url = urlsplit(reference or "")
    match = re.fullmatch(r"/l/(mp_[0-9a-z]{1,64})", url.path)
    token = parse_qs(url.query).get("t", [""])[0]
    if url.hostname != "mailmanapi.com" or not match or not re.fullmatch(r"[\w-]{8,200}", token):
        raise ValueError("Not a MailmanAPI letter link")
    return match.group(1), token


def _postal_address(lob_address: dict[str, str]) -> dict[str, str]:
    """Lob's address fields (also the format of mail.return_address) as MailmanAPI's."""
    address = {
        "name": lob_address.get("name", "")[:40],
        "line1": lob_address.get("address_line1", ""),
        "line2": lob_address.get("address_line2", ""),
        "city": lob_address.get("address_city", ""),
        "state": lob_address.get("address_state", ""),
        "zip": lob_address.get("address_zip", ""),
    }
    return {field: value for field, value in address.items() if value}


class MailmanAPIGateway(LobMailGateway):
    """Draft a FOIA letter that the requester approves and pays for on a web page.

    The letter itself and the address parsing are the Lob gateway's. The
    default service is Certified Mail with an electronic return receipt,
    because the letter says "return receipt requested".
    """

    def __init__(
        self,
        return_address: dict[str, str],
        service: str = "certified_err",
        egress: EgressPolicy | None = None,
    ):
        if service not in SERVICES:
            raise ValueError(f"Unknown mail service {service!r}. Use: {', '.join(SERVICES)}")
        super().__init__("", return_address, use_certified=service != "first_class", egress=egress)
        self.service = service

    async def _letter(self, method: str, reference: str, action: str = "") -> dict[str, Any]:
        letter_id, token = _split_reference(reference)
        url = f"{MAIL_API}/{letter_id}{action}?t={token}"
        return await api_request(self.egress, PROVIDER, method, url)

    async def send(self, payload: DeliveryPayload) -> DeliveryResult:
        """Make the draft. PENDING means: not mailed, open metadata["approval_url"]."""
        try:
            letter = await api_request(
                self.egress,
                PROVIDER,
                "POST",
                MAIL_API,
                headers={"Idempotency-Key": f"openfoia-{uuid.uuid4()}"},
                json={
                    "product": "letter",
                    "service": self.service,
                    "to": _postal_address(self._parse_address(payload.recipient_address)),
                    "from": _postal_address(self.return_address),
                    "document": {"html": self._generate_letter_html(payload)},
                },
            )
            if not letter.get("approval_url") or not letter.get("mail_url"):
                raise GatewayAPIError(f"{PROVIDER} accepted the letter but returned no link")
        except TorUnavailableError as e:
            return self._failed("", tor_unavailable_message(e))
        except Exception as e:
            logger.error("Letter draft failed: %s", e)
            return self._failed("", str(e) or type(e).__name__)

        warning = letter.get("address_warning") or {}
        return DeliveryResult(
            status=DeliveryStatus.PENDING,
            reference_id=str(letter["mail_url"]),
            cost_cents=letter.get("total_cents"),
            metadata={
                "approval_url": letter["approval_url"],
                "address_warning": warning.get("message"),
                "pages": letter.get("pages"),
                "mail_type": self.service,
                "egress": "tor" if self.egress.is_tor else "direct",
            },
        )

    async def check_status(self, reference_id: str) -> DeliveryResult:
        """Where the letter is: PENDING until USPS has it, whether paid for or not."""
        try:
            letter = await self._letter("GET", reference_id)
        except Exception as e:
            return self._failed(reference_id, str(e) or type(e).__name__)

        state = letter.get("state")
        status = DeliveryStatus.PENDING
        if state in _MAILED:
            status = DeliveryStatus.SENT
        elif state in _DELIVERED:
            status = DeliveryStatus.DELIVERED
        elif state in _ENDED:
            status = DeliveryStatus.CANCELLED if state == "canceled" else DeliveryStatus.FAILED
        return DeliveryResult(
            status=status,
            reference_id=reference_id,
            cost_cents=letter.get("total_cents"),
            metadata={
                "state": state,
                "tracking_number": letter.get("tracking_number"),
                "receipt_url": letter.get("receipt_url"),
                "tracking_events": letter.get("timeline") or [],
                "carrier": "USPS",
            },
        )

    async def cancel(self, reference_id: str) -> bool:
        """Cancel a draft, or a paid letter within 30 minutes of its approval."""
        try:
            await self._letter("POST", reference_id, "/cancel")
            return True
        except Exception as e:
            logger.warning("Failed to cancel letter: %s", e)
            return False

    def estimate_cost(self, payload: DeliveryPayload) -> int:
        first, extra = SERVICES[self.service]
        return first + (self._estimate_pages(payload) - 1) * extra

    @staticmethod
    def _failed(reference_id: str, message: str) -> DeliveryResult:
        return DeliveryResult(
            status=DeliveryStatus.FAILED, reference_id=reference_id, error_message=message
        )
