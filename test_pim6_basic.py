#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2018-2022  David Lamparter for NetDEF, Inc.
"""
Basic IPv6 PIM test.
"""

import re

from topotato.v1 import *
from topotato.multicast import *
from topotato.scapy import ScapySend
from scapy.layers.inet6 import (
    IPv6,
    ICMPv6MLReport2,
    ICMPv6MLDMultAddrRec,
    IPv6ExtHdrHopByHop,
    RouterAlert,
)
from scapy.layers.inet import (
    UDP,
)


@topology_fixture()
def topology(topo):
    """
    [ h1 ]--{ lan }--[ r1 ]---[ r2 ]---[ h2 ]
    """


class FRRConfigured(RouterFRR):
    zebra = """
    #% extends "boilerplate.conf"
    #% block main
    debug zebra events
    debug zebra packet
    debug zebra rib detailed
    debug zebra nht detailed
    #% endblock
    """

    pim6d = """
    #% extends "boilerplate.conf"
    #% block main
    #%   if frr.has_defun("debug_mld_cmd")
    debug mld
    #%   endif
    debug pimv6 trace
    !
    interface lo
     ipv6 pim
    ##
    #%     for iface in router.ifaces
    !
    interface {{ iface.ifname }}
     ipv6 pim
     ipv6 pim hello 1 5
     ipv6 mld
    #%     endfor
    !
    ipv6 pim rp {{ routers['r1'].lo_ip6[0].ip }} ff00::/8
    #% endblock
    """


class FRRConfR1(FRRConfigured):
    staticd = """
    #% extends "boilerplate.conf"
    #% block main
    ipv6 route {{ routers['r2'].lo_ip6[0].ip }}/128 {{ routers['r2'].iface_to('r1').ll6 }} {{ router.iface_to('r2').ifname }}
    #% endblock
    """


class FRRConfR2(FRRConfigured):
    staticd = """
    #% extends "boilerplate.conf"
    #% block main
    ipv6 route {{ routers['r1'].lo_ip6[0].ip }}/128 {{ routers['r1'].iface_to('r2').ll6 }} {{ router.iface_to('r1').ifname }}
    ipv6 route {{ topo.lans['lan'].ip6[0] }} {{ routers['r1'].iface_to('r2').ll6 }} {{ router.iface_to('r1').ifname }}
    #% endblock
    """


class Setup(TopotatoNetwork, topo=topology):
    r1: FRRConfR1
    r2: FRRConfR2
    h1: Host
    h2: Host


class PIM6Basic(TestBase, AutoFixture, setup=Setup):
    @topotatofunc
    def prepare(self, topo, h1, h2, r1, r2):
        self.receiver = MulticastReceiver(h2, h2.iface_to("r2"))

        for rt in [r1, r2]:
            yield from AssertVtysh.make(rt, "zebra", "show ipv6 route")

        self.receiver = MulticastReceiver(h2, h2.iface_to("r2"))

        yield from AssertVtysh.make(r1, "pim6d", "show ipv6 pim rp-info")
        yield from AssertVtysh.make(
            r2,
            "pim6d",
            "show ipv6 pim rp-info",
            f"""
        RP address  group/prefix-list  OIF    I am RP  Source  Group-Type
        { r1.lo_ip6[0].ip }     ff00::/8           r2-r1  no       Static  ASM

        """,
            maxwait=5.0,
        )

    @topotatofunc
    def test_ssm(self, topo, h1, h2, r1, r2):
        """
        Join a (S,G) on MLD and try forwarding a packet on it.
        """
        srcaddr = h1.iface_to("lan").ip6[0].ip

        yield from self.receiver.join("ff05::2345", srcaddr)

        logchecks = yield from AssertLog.make(
            r2,
            "pim6d",
            re_mld_sg("r2-h2", srcaddr, "ff05::2345", "NOINFO => JOIN"),
            maxwait=3.0,
        )

        @logchecks.skip_on_exception
        def need_debug_mld(testitem):
            testitem.instance.r2.require_defun("debug_mld_cmd")

        yield from AssertLog.make(
            r1,
            "pim6d",
            re.compile(
                rf"pim_forward_start: \(S,G\)={re_sg(srcaddr, 'ff05::2345')} oif=r1-r2"
            ),
            maxwait=3.0,
        )

        ip = IPv6(hlim=255, src=srcaddr, dst="ff05::2345")
        udp = UDP(sport=9999, dport=9999)
        yield from ScapySend.make(
            h1,
            "h1-lan",
            pkt=ip / udp,
        )
        yield from ScapySend.make(
            h1,
            "h1-lan",
            pkt=ip / udp,
        )
        yield from ScapySend.make(
            h1,
            "h1-lan",
            pkt=ip / udp,
        )

        def expect_pkt(ipv6: IPv6, udp: UDP):
            return (
                ipv6.src == str(srcaddr)
                and ipv6.dst == "ff05::2345"
                and udp.dport == 9999
            )

        yield from AssertPacket.make("r2_h2", maxwait=4.0, pkt=expect_pkt)
