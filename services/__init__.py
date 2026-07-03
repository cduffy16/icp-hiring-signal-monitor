"""Shared data-access layer for Salesforce, Gong, and website enrichment.

This package is the single place connection/auth/query logic lives. Both the
MCP server (mcp_server.py) and any future callers should import from here
instead of re-implementing Salesforce or Gong access.
"""
