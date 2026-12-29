"""Schedule: reminders, routines and the morning summary (K09, K24 scheduling, K30;
L1, L3, L4; plan 1038-1061). APScheduler 3 with SQLAlchemy in schedule.db; reminders
missed while the PC was off or asleep run at boot or on resume.

api.py      shared contract (foundation)
service.py  subsystem: backend slot "schedule", socket "reminders", status row, resume
store.py    the backend: jobs, triggers, delivery (notify, Say, brain.submit)
when.py     "em 20 minutos", "in 20m", "às 15h", ISO; repeats; time display
briefs.py   the scheduled-request context, the morning brief and option
notify.py   desktop notifications (desktop-notifier)
wake.py     logind PrepareForSleep and the clock-jump check
lock.py     is the screen locked? org.gnome.ScreenSaver (read only)
text.py     strings (en, pt)

Owner: schedule.
"""
