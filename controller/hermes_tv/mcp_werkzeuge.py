"""MCP-Werkzeuge für den Hermes Agent."""

from __future__ import annotations

from typing import Any, Callable

from mcp.server.fastmcp import FastMCP

from .steuerung import Steuerung

ANLEITUNG = (
    "Steuert den Fernseher im Zimmer von Max. Zeigt Frigate-Kameras einzeln oder mehrere, "
    "God's Eye View (3D-Globus mit Live-Kameras weltweit) und einen Startbildschirm. "
    "Rufe zuerst tv_kameras auf, wenn du nicht weißt, wie eine Kamera heißt. "
    "'Hermes, zurück' heißt Startbildschirm (tv_zurueck), 'Hermes, fertig' gibt den Fernseher zurück (tv_fertig)."
)


def baue_mcp(hole_steuerung: Callable[[], Steuerung]) -> FastMCP:
    # host=0.0.0.0 schaltet den Schutz ab, der nur localhost zulässt: Hermes läuft auf einem anderen Rechner.
    mcp = FastMCP("hermes-tv", instructions=ANLEITUNG, host="0.0.0.0", stateless_http=True, json_response=True)

    @mcp.tool()
    async def tv_anzeigen(
        ansicht: str,
        kameras: list[str] | None = None,
        ort: str | None = None,
        dauer_s: float | None = None,
    ) -> dict[str, Any]:
        """Zeigt etwas auf dem Fernseher und schaltet ihn bei Bedarf ein.

        ansicht: "kamera" (eine Kamera im Vollbild), "mehrfach" (mehrere Kameras), "gev" (God's Eye View),
        "kombi" (God's Eye View plus Kameras), "start" (Startbildschirm) oder "test" (Testbild).
        kameras: Namen oder Aliase, z. B. ["Haustür"] oder ["alle"]. ort: Ort für God's Eye View.
        dauer_s: Anzeigedauer in Sekunden, danach wechselt der Fernseher auf seinen Standard-Eingang.
        """
        return await hole_steuerung().anzeigen(ansicht, kameras, ort, dauer_s)

    @mcp.tool()
    async def tv_kameras() -> dict[str, Any]:
        """Listet alle Kameras und Gruppen mit ihren Aliasen."""
        s = hole_steuerung()
        return {
            "kameras": [{"name": k.name, "titel": k.anzeigename, "aliase": k.aliase} for k in s.cfg.kameras],
            "gruppen": {n: {"kameras": g.kameras, "aliase": g.aliase} for n, g in s.cfg.gruppen.items()},
        }

    @mcp.tool()
    async def tv_status() -> dict[str, Any]:
        """Aktuelle Ansicht, Restzeit und ob Pi und Fernseher erreichbar sind."""
        z = hole_steuerung().schnappschuss()
        return {k: z[k] for k in ("ansicht", "kameras", "ort", "bis", "rueckgabe", "tv")}

    @mcp.tool()
    async def tv_zurueck() -> dict[str, Any]:
        """Zurück zum Startbildschirm ("Hermes, zurück"). Der Fernseher bleibt auf dem Dashboard."""
        return await hole_steuerung().zurueck()

    @mcp.tool()
    async def tv_fertig() -> dict[str, Any]:
        """Beendet die Anzeige ("Hermes, fertig") und schaltet den Fernseher auf seinen Standard-Eingang."""
        return await hole_steuerung().fertig()

    @mcp.tool()
    async def tv_ein() -> dict[str, Any]:
        """Schaltet den Fernseher ein und auf das Dashboard."""
        return await hole_steuerung().tv_ein()

    @mcp.tool()
    async def tv_aus() -> dict[str, Any]:
        """Schaltet den Fernseher aus (Standby)."""
        return await hole_steuerung().tv_aus()

    @mcp.tool()
    async def gev_fliegen(ort: str) -> dict[str, Any]:
        """Zeigt God's Eye View für einen Ort, z. B. "New York" oder "Kreuzberg Rhön"."""
        s = hole_steuerung()
        ergebnis = await s.anzeigen("gev", ort=ort)
        if ergebnis.get("ok") and not s.cfg.gev.ort_url_vorlage:
            ergebnis["hinweis"] = (
                "God's Eye View wird angezeigt, kann den Ort aber noch nicht selbst anfliegen. "
                "Die Steuerung des Globus folgt in Phase 5."
            )
        return ergebnis

    return mcp
