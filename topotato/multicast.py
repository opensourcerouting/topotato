#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2018-2021  David Lamparter for NetDEF, Inc.
"""
Multicast Assertions/Modifiers for topotato tests
"""

import ipaddress
import re
import socket
import struct

import typing
from typing import Any, Optional

from .base import skiptrace
from .assertions import TopotatoModifier

if typing.TYPE_CHECKING:
    from . import toponom


__all__ = [
    "MulticastReceiver",
    "re_mld_sg",
    "re_sg",
]

# these definitions are sadly missing from socket.* as of python 3.10

SOL_IPV6: int = getattr(socket, "SOL_IPV6", 41)

MCAST_JOIN_GROUP: int = getattr(socket, "MCAST_JOIN_GROUP", 42)
MCAST_BLOCK_SOURCE: int = getattr(socket, "MCAST_BLOCK_SOURCE", 43)
MCAST_UNBLOCK_SOURCE: int = getattr(socket, "MCAST_UNBLOCK_SOURCE", 44)
MCAST_LEAVE_GROUP: int = getattr(socket, "MCAST_LEAVE_GROUP", 45)
MCAST_JOIN_SOURCE_GROUP: int = getattr(socket, "MCAST_JOIN_SOURCE_GROUP", 46)
MCAST_LEAVE_SOURCE_GROUP: int = getattr(socket, "MCAST_LEAVE_SOURCE_GROUP", 47)


def re_sg(source, group, vrf="default") -> str:
    """
    Regex for (S,G) in FRR logs, with or without the (vrf:id:table) prefix.
    """
    return rf"(?:\({re.escape(vrf)}:\d+:\d+\))?" + re.escape(f"({source},{group})")


def re_mld_sg(ifname, source, group, msg, vrf="default") -> re.Pattern:
    """
    Regex for the pim6d MLD (S,G) log messages.

    FRR up to 10.8: ``[MLD vrf:ifname (S,G)] msg``, later versions:
    ``[MLD ifname (vrf:id:table)(S,G)] msg``.
    """
    ifname = re.escape(ifname)
    prefix = rf"(?:{re.escape(vrf)}:{ifname}|{ifname})"
    return re.compile(rf"\[MLD {prefix} {re_sg(source, group, vrf)}\] {re.escape(msg)}")


class Sockaddr:
    def __init__(self, addr, ifindex=0, port=0):
        self._addr = addr
        self._ifindex = ifindex
        self._port = port

    def bytes(self):
        data = b""

        if self._addr.version == 4:
            data += struct.pack("@H", socket.AF_INET)
            data += struct.pack(">H", self._port)
            data += self._addr.packed
        elif self._addr.version == 6:
            data += struct.pack("@H", socket.AF_INET6)
            data += struct.pack(">HI", self._port, 0)
            data += self._addr.packed
            data += struct.pack("@I", self._ifindex)

        return data.ljust(128, b"\00")


class MulticastReceiver:
    """
    Join an IP (v4/v6) multicast group on a specified host and interface.
    """

    _rtr: "toponom.Router"
    _iface: "toponom.LinkIface"

    def __init__(self, rtr, iface):
        self._rtr = rtr
        self._iface = iface

        self._sock = None
        self._ifindex = None

    def _get_sock_ifindex(self, router, af):
        if not self._sock:
            with router:
                with router.ctx_until_stop(
                    socket.socket(af, socket.SOCK_DGRAM, 0)
                ) as sock:
                    self._sock = sock
                    self._ifindex = socket.if_nametoindex(self._iface.ifname)

        return self._sock, self._ifindex

    class Action(TopotatoModifier):
        _rtr: "toponom.Router"
        _cmdobj: "MulticastReceiver"
        _group: Any
        _source: Any

        group_opt: Optional[int] = None
        source_opt: Optional[int] = None

        # pylint: disable=too-many-arguments
        def __init__(self, *, name, cmdobj, group, source=None, **kwargs):
            _group = ipaddress.ip_address(group)
            _source = source and ipaddress.ip_address(source)
            assert _source is None or _source.version == _group.version

            name = "%s:%s/%s/multicast-%s[%s,%s]" % (
                name,
                cmdobj._rtr.name,
                cmdobj._iface.ifname,
                self.__class__.__name__.lower(),
                _source or "*",
                _group,
            )
            super().__init__(name=name, **kwargs)
            self._cmdobj = cmdobj
            self._rtr = cmdobj._rtr
            self._group = _group
            self._source = _source

        def __call__(self):
            router = self.instance.routers[self._rtr.name]

            if self._group.version == 4:
                af = socket.AF_INET
                sol = socket.SOL_IP
            elif self._group.version == 6:
                af = socket.AF_INET6
                sol = SOL_IPV6
            else:
                raise ValueError("unknown address family in %r" % self._group)

            sock, ifindex = self._cmdobj._get_sock_ifindex(router, af)

            # 64-bit architectures have padding between ifindex and sockaddr
            arg = struct.pack("@I", ifindex).ljust(struct.calcsize("@L"), b"\0")
            arg += Sockaddr(self._group).bytes()
            if self._source is None:
                sock.setsockopt(sol, self.group_opt, arg)
            else:
                arg += Sockaddr(self._source).bytes()
                sock.setsockopt(sol, self.source_opt, arg)

    class Join(Action):
        group_opt = MCAST_JOIN_GROUP
        source_opt = MCAST_JOIN_SOURCE_GROUP

    class Leave(Action):
        group_opt = MCAST_LEAVE_GROUP
        source_opt = MCAST_LEAVE_SOURCE_GROUP

    class Block(Action):
        source_opt = MCAST_BLOCK_SOURCE

    class Unblock(Action):
        source_opt = MCAST_UNBLOCK_SOURCE

    @skiptrace
    def join(self, group, source=None):
        yield from self.Join.make(cmdobj=self, group=group, source=source)

    @skiptrace
    def leave(self, group, source=None):
        yield from self.Leave.make(cmdobj=self, group=group, source=source)

    @skiptrace
    def block(self, group, source):
        yield from self.Block.make(cmdobj=self, group=group, source=source)

    @skiptrace
    def unblock(self, group, source):
        yield from self.Unblock.make(cmdobj=self, group=group, source=source)
