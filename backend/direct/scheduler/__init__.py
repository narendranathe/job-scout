"""Scheduler and alerts for JobScout Direct Sourcing (stream 05).

* :mod:`direct.scheduler.digest`   new-PASS digest (4x/day) + daily heartbeat
* :mod:`direct.scheduler.alarms`   coverage alarms with de-duplication state
* :mod:`direct.scheduler.delivery` Discord / Telegram delivery (retry, record, dry-run)
* :mod:`direct.scheduler.state`    tables and small helpers owned by this package

Importing this package never touches the network or optional dependencies; the
Discord/Telegram senders in ``alerts.notifier`` are imported lazily at send time.
"""
