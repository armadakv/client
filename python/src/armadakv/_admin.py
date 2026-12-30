"""Cluster membership and table management."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from google.protobuf import json_format

from ._proto import armada_pb2, armada_pb2_grpc
from ._transport import Transport
from .models import (
    CreateTableResponse,
    DeleteTableResponse,
    ListTablesResponse,
    MemberListResponse,
    StatusResponse,
)

__all__ = ["ClusterMixin", "TablesMixin"]

logger = logging.getLogger("armadakv")


class ClusterMixin:
    """Cluster calls; mixed into :class:`~armadakv.Client`."""

    _transport: Transport

    async def member_list(self, *, timeout: float | None = None) -> MemberListResponse:
        """List the current cluster membership."""
        resp = await self._transport.unary(
            armada_pb2_grpc.ClusterStub,
            "MemberList",
            armada_pb2.MemberListRequest(),
            repeatable=True,
            timeout=timeout,
        )
        return MemberListResponse._from_proto(resp)

    async def status(self, endpoint: str, *, timeout: float | None = None) -> StatusResponse:
        """Get the status of one endpoint, over a connection of its own."""
        tr = self._transport
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        conn = await tr.dial(endpoint, timeout)
        remaining = None if deadline is None else max(deadline - loop.time(), 0.0)
        try:
            resp = await armada_pb2_grpc.ClusterStub(conn.channel).Status(
                armada_pb2.StatusRequest(config=True),
                metadata=tr.metadata(conn),
                **tr.call_kwargs(remaining),
            )
        finally:
            await tr.release(conn)
        return StatusResponse._from_proto(resp)

    async def sync(self, *, timeout: float | None = None) -> None:
        """Replace the client's endpoints with the client URLs of the cluster members."""
        members = await self.member_list(timeout=timeout)
        endpoints = [url for m in members.members if m.name for url in m.client_urls]
        self._transport.set_endpoints(endpoints)
        logger.debug("set Armada endpoints by sync %s", endpoints)


class TablesMixin:
    """Table management calls; mixed into :class:`~armadakv.Client`."""

    _transport: Transport

    async def create_table(
        self,
        name: str,
        *,
        config: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> CreateTableResponse:
        """Create a table. ``config`` is the optional table configuration."""
        req = armada_pb2.CreateTableRequest(name=name)
        if config:
            json_format.ParseDict(dict(config), req.config)
        resp = await self._transport.unary(
            armada_pb2_grpc.TablesStub, "Create", req, repeatable=False, timeout=timeout
        )
        return CreateTableResponse(resp.id)

    async def delete_table(self, name: str, *, timeout: float | None = None) -> DeleteTableResponse:
        """Delete a table."""
        await self._transport.unary(
            armada_pb2_grpc.TablesStub,
            "Delete",
            armada_pb2.DeleteTableRequest(name=name),
            repeatable=False,
            timeout=timeout,
        )
        return DeleteTableResponse()

    async def list_tables(self, *, timeout: float | None = None) -> ListTablesResponse:
        """List all registered tables."""
        resp = await self._transport.unary(
            armada_pb2_grpc.TablesStub,
            "List",
            armada_pb2.ListTablesRequest(),
            repeatable=True,
            timeout=timeout,
        )
        return ListTablesResponse._from_proto(resp)
