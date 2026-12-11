"""Pytest settings for the localnet folder."""

# localnet/state holds the data roots of local rounds, including factory output with its own tests. Collecting a
# test imports it, so pytest must never collect anything there: that would run untrusted factory output here.
collect_ignore = ["state"]
