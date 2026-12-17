"""Delivery service: sends prepared HTTP notifications, reliably.

Extracted from the Healthchecks monolith. Does not import anything from `hc`
and does not read the monolith's database.

"""
