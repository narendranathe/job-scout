"""Honest gap reporting for portals that are NOT collected.

Targets with ``ats = "portal_unsupported"`` are employers whose career site is
manual-only or has no public, unauthenticated, allowed feed (decision records
in ``backend/direct/docs/portals.md``).  The collector makes NO request: it
returns an explicit ``unsupported`` or ``restricted`` coverage entry carrying
the reason and the careers search URL, so the coverage dashboard shows the gap
and a human can check the site by hand.  It never returns ``ok`` or ``empty``
(an empty-ok result would look like "no jobs" instead of "not checked") and it
never returns roles.

Target params: ``status`` (``unsupported`` | ``restricted``; anything else is
treated as ``unsupported``), ``reason`` (short text), ``search_url`` (careers
search page for the manual check), ``decided`` (ISO date of the decision).
"""

from __future__ import annotations

from direct.collectors.base import CollectContext, Collector, CollectResult, register_collector
from direct.collectors.portal_common import Notes, entry, param_str
from direct.models import Target

STATUSES = ("unsupported", "restricted")


@register_collector("portal_unsupported")
class UnsupportedPortalCollector(Collector):
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        status = param_str(target, "status", "unsupported")
        if status not in STATUSES:
            status = "unsupported"
        notes = Notes()
        notes.add("reason", param_str(target, "reason", "no compliant public feed; not collected"))
        search_url = param_str(target, "search_url") or target.careers_url
        if search_url:
            notes.add("manual_check", search_url)
        decided = param_str(target, "decided")
        if decided:
            notes.add("decided", decided)
        return CollectResult([], entry(target, status, count=0, notes=notes))
