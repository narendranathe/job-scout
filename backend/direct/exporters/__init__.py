"""Read-only exporters: turn ``direct.db`` into small, public-safe JSON.

* :mod:`direct.exporters.coverage` coverage document (targets, alarms, funnel,
  freshness) for the dashboard
* :mod:`direct.exporters.shards`   paginated PASS/MAYBE role pages

Nothing here writes to the database or touches the network, and importing the
package pulls in no optional dependencies.
"""
