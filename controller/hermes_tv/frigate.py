"""Zugriff auf Frigate, auch über den Port mit Anmeldung (8971, HTTPS mit eigenem Zertifikat)."""

from __future__ import annotations

import logging

import httpx

from .config import Frigate

log = logging.getLogger(__name__)


class FrigateClient:
    def __init__(self, cfg: Frigate) -> None:
        self.cfg = cfg
        self._client: httpx.AsyncClient | None = None
        self._angemeldet = False

    @property
    def aktiv(self) -> bool:
        return bool(self.cfg.url)

    def _basis(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.cfg.url.rstrip("/"), verify=self.cfg.tls_pruefen, timeout=10, follow_redirects=True
            )
        return self._client

    async def _anmelden(self) -> None:
        if not self.cfg.benutzer:
            return
        r = await self._basis().post("/api/login", json={"user": self.cfg.benutzer, "password": self.cfg.passwort or ""})
        if r.status_code >= 400:
            log.warning("Anmeldung bei Frigate fehlgeschlagen (HTTP %s)", r.status_code)
            return
        self._angemeldet = True
        log.info("Bei Frigate angemeldet")

    async def holen(self, pfad: str) -> httpx.Response:
        """GET mit automatischer (Neu-)Anmeldung."""
        client = self._basis()
        if self.cfg.benutzer and not self._angemeldet:
            await self._anmelden()
        r = await client.get(pfad)
        if r.status_code == 401 and self.cfg.benutzer:
            await self._anmelden()
            r = await client.get(pfad)
        return r

    async def schliessen(self) -> None:
        if self._client:
            await self._client.aclose()
