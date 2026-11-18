"""Ingest Studio: from landing folder to bronze tables, with Databricks Labs sdp-meta."""

__version__ = "1.0.0"

# The sdp-meta release that the onboarding job and the pipeline install.
SDP_META_VERSION = "0.1.0"
SDP_META_PACKAGE = f"databricks-labs-sdp-meta=={SDP_META_VERSION}"
