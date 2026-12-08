"""The application every front end shares: the configuration directory's
files, signing in and renewing, the account a workspace is bound to, saved
workspaces, pinning, and a cleanup run from the saved workspace to its
outcomes.

What only a front end can do, such as asking a person or showing progress,
reaches the application as callbacks, and its entry points that reach a
service are coroutines, which a front end runs in its own event loop.

Internal: no library promise is made for it. It imports no front end, and
no Typer, Click, or Rich.
"""
