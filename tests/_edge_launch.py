"""The one place that builds the command line for a throwaway headless Edge/Chrome.

A fresh --user-data-dir makes Edge sign in to the machine's Microsoft account,
start syncing and load extensions unless it is told not to, so every test that
starts a browser must pass all of the privacy flags below. Build the command
with edge_args(); do not write a browser command line inline in a test.
"""
from __future__ import annotations

# The privacy flags every throwaway browser needs, whatever the test does.
PRIVACY_FLAGS = (
    "--inprivate",
    "--disable-sync",
    "--disable-extensions",
    "--disable-features=msImplicitSignin",
    "--no-first-run",
)


def edge_args(browser: str, port: int, profile_dir, window_size: str = "900,600",
              extra: tuple = ()) -> list[str]:
    """Full argv for a headless browser on DevTools *port* with its profile in
    *profile_dir*: the privacy flags, the DevTools flags, then *extra*."""
    return [
        browser,
        "--headless=new",
        *PRIVACY_FLAGS,
        "--remote-debugging-port=%d" % port,
        "--remote-allow-origins=*",
        "--window-size=%s" % window_size,
        "--user-data-dir=%s" % profile_dir,
        *extra,
        "about:blank",
    ]
