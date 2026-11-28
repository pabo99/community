"""Periodic job scheduling foundation (M1-12b).

APScheduler acts only as a *producer* of jobs through ``JobQueue.enqueue_once``.
Importing any module of this package has no side effects: no engine, session or
database connection, no threads, no APScheduler scheduler instance and no job
type registration.
"""
