"""Pytest settings for the runner's package folder."""

# runner/data is the runner's default data folder, and factories write code there: every build's project,
# tests included. Collecting a test imports it, so pytest must never collect anything there: that would run
# untrusted factory output on this machine.
collect_ignore = ["data"]
