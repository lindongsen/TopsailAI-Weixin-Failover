"""Primary-secondary failover coordinator for the WeChat bridge.

Author: DawsonLin
Purpose: Keep exactly one host polling the WeChat bot, using a one-way
heartbeat and permission seam from the primary to the secondary.
"""

__all__ = ["config", "protocol"]
