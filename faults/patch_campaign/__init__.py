"""Patch-campaign spike: run the update-patch corpus through the cluster on an interval.

It drives each patch through build, load, rollout and revert in turn, outside a scored episode:
a way to exercise the patch corpus against the cluster, not part of the benchmark's run loop.
"""
