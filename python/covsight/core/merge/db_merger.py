'''
Created on Jan 5, 2021

@author: mballance
'''
import copy
from collections import OrderedDict
from typing import Dict, List, Optional

from covsight.core.api import CoverTypeT
from covsight.core.api import HistoryNodeKind
from covsight.core.api import ScopeTypeT
from covsight.core.api import SourceInfo
from covsight.core.api import SourceT
from covsight.core.api import UCIS
from covsight.core.api.enums.cover_flags import EXCLUDED
from covsight.core.api.unimpl_error import UnimplError

_ALL = 0xFFFFFFFFFFFFFFFF
_EXCLUDED = int(EXCLUDED)

#: Covergroup options copied from the first source (getter, setter).
_CVG_OPTIONS = (
    ("getAtLeast", "setAtLeast"), ("getAutoBinMax", "setAutoBinMax"),
    ("getPerInstance", "setPerInstance"),
    ("getMergeInstances", "setMergeInstances"),
    ("getDetectOverlap", "setDetectOverlap"), ("getStrobe", "setStrobe"),
    ("getComment", "setComment"),
)

#: Toggle-scope metadata copied from the first source.
_TOGGLE_META = (
    ("getCanonicalName", "setCanonicalName"),
    ("getToggleMetric", "setToggleMetric"), ("getToggleType", "setToggleType"),
    ("getToggleDir", "setToggleDir"), ("getNumBits", "setNumBits"),
)

#: History-node fields copied from each source node.
_HISTORY_FIELDS = tuple(("get" + f, "set" + f) for f in (
    "TestStatus", "SimTime", "TimeUnit", "RunCwd", "CpuTime", "Seed", "Cmd",
    "Args", "Compulsory", "Date", "UserName", "Cost", "ToolCategory",
    "VendorId", "VendorTool", "VendorToolVersion", "SameTests", "Comment",
))


class DbMerger(object):
    """Merge UCIS databases into one: the structural union of their scope
    trees, with the hit counts of matching cover items summed.

    Scopes match by (type, name) under matching parents, and cover items by
    (name, cover type) within matching scopes; a name repeated under one
    parent matches by occurrence.  Everything else -- flags, source
    locations, weights, goals, at_least, attributes, tags, covergroup options,
    toggle metadata -- comes from the first source that has the scope or item.
    Every scope and cover-item type is merged; none is special-cased away.

    Per-test contributions follow their test and their bins, whose numbers
    both change in the merge.

    An exclusion counts as a flag: one made only in a later source is lost.
    After a merge, ``lost_exclusions`` has the number of such bins per source.
    """

    def __init__(self):
        self.dst_db = None
        self.lost_exclusions: List[int] = []

    def merge(self, dst_db, src_db_l: List[UCIS]):
        self.dst_db = dst_db
        self._du_m: Dict[int, object] = {}       # id(src DU) -> dst DU
        self._du_name_m: Dict[tuple, object] = {}  # (type, name) -> dst DU
        # Per source with contributions: (src scope, position, dst scope,
        # position) of each cover item, positions being in coverItems() order.
        self._item_moves: Dict[int, List[tuple]] = {
            i: [] for i, db in enumerate(src_db_l)
            if getattr(db, "_per_test_data", None)}
        self.lost_exclusions = [0] * len(src_db_l)
        self._merge_children(dst_db, list(src_db_l))
        dst_nodes = self._merge_history_nodes(dst_db, src_db_l)
        if self._item_moves:
            self._merge_contributions(dst_db, src_db_l, dst_nodes)

    # ------------------------------------------------------------------
    # Scopes
    # ------------------------------------------------------------------
    @staticmethod
    def _group(items, key):
        """``OrderedDict`` of key -> [obj per source]; the n-th repeat of a
        key within one source pairs with the n-th repeat in the others."""
        groups: Dict[tuple, List] = OrderedDict()
        for i, objs in enumerate(items):
            seen: Dict[tuple, int] = {}
            for obj in objs:
                k = key(obj)
                n = seen.get(k, 0)
                seen[k] = n + 1
                groups.setdefault(k + (n,), [None] * len(items))[i] = obj
        return groups

    def _merge_children(self, dst_parent, src_parents):
        children = [list(p.scopes(ScopeTypeT.ALL)) if p is not None else []
                    for p in src_parents]
        groups = self._group(
            children, lambda s: (int(s.getScopeType()), s.getScopeName()))

        # Design units first: instances refer to them.
        order = sorted(groups.items(),
                       key=lambda kv: not ScopeTypeT.DU_ANY(ScopeTypeT(kv[0][0])))
        coverpoints: Dict[str, object] = {}
        for (stype, name, _), srcs in order:
            stype = ScopeTypeT(stype)
            src0 = next(s for s in srcs if s is not None)
            dst = self._create_scope(dst_parent, src0, stype, coverpoints)
            if stype == ScopeTypeT.COVERPOINT:
                coverpoints[name] = dst
            if ScopeTypeT.DU_ANY(stype):
                for s in srcs:
                    if s is not None:
                        self._du_m[id(s)] = dst
                self._du_name_m[(int(stype), name)] = dst
            self._copy_scope_data(dst, srcs)
            self._merge_items(dst, srcs)
            self._merge_children(dst, srcs)
            if stype == ScopeTypeT.FSM and hasattr(dst, "_states"):
                from covsight.core.ncdb.fsm import FsmReader
                FsmReader()._rebuild(dst, {})

    def _create_scope(self, dst_parent, src, stype, coverpoints):
        name = src.getScopeName()
        srcinfo = self._srcinfo(src.getSourceInfo())
        weight = src.getWeight() if hasattr(src, "getWeight") else 1
        source = self._source_type(src)
        flags = getattr(src, "m_flags", 0) or 0

        if stype == ScopeTypeT.INSTANCE:
            return dst_parent.createInstance(
                name, srcinfo, weight, source, stype,
                self._dst_du(src.getInstanceDu()), flags)
        if stype == ScopeTypeT.CROSS:
            points = []
            for i in range(src.getNumCrossedCoverpoints()):
                cp_name = src.getIthCrossedCoverpoint(i).getScopeName()
                if cp_name not in coverpoints:
                    raise Exception("Cannot find coverpoint %s when creating cross %s" % (
                        cp_name, name))
                points.append(coverpoints[cp_name])
            return dst_parent.createCross(name, srcinfo, weight, source, points)
        if stype == ScopeTypeT.COVERGROUP and hasattr(dst_parent, "createCovergroup"):
            return dst_parent.createCovergroup(name, srcinfo, weight, source)
        if stype == ScopeTypeT.COVERPOINT and hasattr(dst_parent, "createCoverpoint"):
            return dst_parent.createCoverpoint(name, srcinfo, weight, source)
        if stype == ScopeTypeT.COVERINSTANCE and hasattr(dst_parent, "createCoverInstance"):
            return dst_parent.createCoverInstance(name, srcinfo, weight, source)
        return dst_parent.createScope(name, srcinfo, weight, source, stype, flags)

    def _dst_du(self, src_du):
        if src_du is None:
            return None
        dst = self._du_m.get(id(src_du))
        if dst is None:
            key = (int(src_du.getScopeType()), src_du.getScopeName())
            dst = self._du_name_m.get(key)
        if dst is None:
            # The DU is not in the source's tree (a detached placeholder):
            # give it a home at the top level.
            dst = self.dst_db.createScope(
                src_du.getScopeName(), self._srcinfo(src_du.getSourceInfo()),
                src_du.getWeight(), self._source_type(src_du),
                src_du.getScopeType(), getattr(src_du, "m_flags", 0) or 0)
            self._du_m[id(src_du)] = dst
            self._du_name_m[(int(src_du.getScopeType()), src_du.getScopeName())] = dst
        return dst

    @staticmethod
    def _source_type(scope):
        st = getattr(scope, "m_source", None)
        return st if st is not None else SourceT.NONE

    def _copy_scope_data(self, dst, srcs):
        src0 = next(s for s in srcs if s is not None)
        if hasattr(src0, "getGoal") and hasattr(dst, "setGoal"):
            goal = src0.getGoal()
            if goal is not None and goal != -1:
                dst.setGoal(goal)
        for getter, setter in _CVG_OPTIONS + _TOGGLE_META:
            if hasattr(src0, getter) and hasattr(dst, setter):
                value = getattr(src0, getter)()
                if value is not None:
                    getattr(dst, setter)(value)
        if hasattr(dst, "setAttribute"):
            for s in reversed([s for s in srcs if s is not None]):
                if hasattr(s, "getAttributes"):
                    for k, v in s.getAttributes().items():
                        dst.setAttribute(k, v)
        if hasattr(dst, "addTag"):
            for s in srcs:
                if s is not None and hasattr(s, "getTags"):
                    for t in s.getTags():
                        dst.addTag(t)

    # ------------------------------------------------------------------
    # Cover items
    # ------------------------------------------------------------------
    def _merge_items(self, dst, srcs):
        items = [list(s.coverItems(_ALL)) if s is not None else [] for s in srcs]
        if not any(items):
            return
        groups = self._group(
            items, lambda ci: (ci.getName(), int(ci.getCoverData().type)))
        merged = []
        for (name, _, _), cis in groups.items():
            present = [ci for ci in cis if ci is not None]
            cd = copy.copy(present[0].getCoverData())
            cd.data = sum(ci.getCoverData().data for ci in present)
            srcinfo = next((ci.getSourceInfo() for ci in present
                            if ci.getSourceInfo() is not None), None)
            if len(present) > 1 and not self._is_excluded(present[0]):
                for i, ci in enumerate(cis):
                    if ci is not None and self._is_excluded(ci):
                        self.lost_exclusions[i] += 1
            dst.createNextCover(name, cd, self._srcinfo(srcinfo))
            merged.append(present)

        # createNextCover returns an index or an item depending on the scope
        # class, so pick the new items up by position.
        all_items = list(dst.coverItems(_ALL))
        created = all_items[-len(merged):]
        first = len(all_items) - len(merged)
        for i, moves in self._item_moves.items():
            if not items[i]:
                continue
            src_pos = {id(ci): n for n, ci in enumerate(items[i])}
            for n, cis in enumerate(groups.values()):
                if cis[i] is not None:
                    moves.append((srcs[i], src_pos[id(cis[i])], dst, first + n))
        for dst_ci, present in zip(created, merged):
            if not hasattr(dst_ci, "setAttribute"):
                continue
            for ci in reversed(present):
                if hasattr(ci, "getAttributes"):
                    for k, v in ci.getAttributes().items():
                        dst_ci.setAttribute(k, v)

    @staticmethod
    def _is_excluded(ci) -> bool:
        return bool(int(ci.getCoverData().flags or 0) & _EXCLUDED)

    def _srcinfo(self, si) -> Optional[SourceInfo]:
        """``si`` with its file handle moved into the destination database."""
        if si is None or si.file is None:
            return si
        fh = self.dst_db.createFileHandle(si.file.getFileName(), None)
        return SourceInfo(fh, si.line, si.token)

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------
    def _merge_history_nodes(self, dst_db, src_db_l: List[UCIS]):
        """Copy history nodes from all source databases into *dst_db*.

        Returns, per source, the new nodes in the order of the source's own.
        """
        dst_nodes = []

        def _node_key(n):
            return getattr(n, 'history_id', id(n))

        for db in src_db_l:
            src_nodes = list(db.historyNodes(HistoryNodeKind.ALL))
            src_to_dst = {}

            def _sort_key(n):
                depth = 0
                p = n.getParent()
                while p is not None:
                    depth += 1
                    p = p.getParent()
                return depth

            for src_hn in sorted(src_nodes, key=_sort_key):
                src_parent = src_hn.getParent()
                dst_parent = src_to_dst.get(_node_key(src_parent)) if src_parent is not None else None
                dst_hn = dst_db.createHistoryNode(
                    dst_parent,
                    src_hn.getLogicalName(),
                    src_hn.getPhysicalName(),
                    src_hn.getKind()
                )
                src_to_dst[_node_key(src_hn)] = dst_hn
                self._copy_history_fields(dst_hn, src_hn)
            dst_nodes.append([src_to_dst[_node_key(n)] for n in src_nodes])
        return dst_nodes

    def _merge_contributions(self, dst_db, src_db_l, dst_nodes):
        """Copy which test hit which bin, renumbering both."""
        from covsight.core.ncdb.dfs_util import (
            local_bin_indices, scope_bin_bases)

        def _flat_index(bases, local, scope, pos):
            if id(scope) not in local:
                local[id(scope)] = local_bin_indices(scope)
            return bases[id(scope)] + local[id(scope)][pos]

        node_index = {id(n): i for i, n in enumerate(
            dst_db.historyNodes(HistoryNodeKind.ALL))}
        # The numbering is cached on the database, and the caller may still
        # add scopes to this one: drop it before and after.
        dst_db._dfs_scope_cache = dst_db._scope_bin_base_cache = None
        dst_bases, dst_local = scope_bin_bases(dst_db), {}
        for i, moves in self._item_moves.items():
            src_bases, src_local = scope_bin_bases(src_db_l[i]), {}
            bin_map = {
                _flat_index(src_bases, src_local, src, src_pos):
                _flat_index(dst_bases, dst_local, dst, dst_pos)
                for src, src_pos, dst, dst_pos in moves}
            for hist_idx, bins in src_db_l[i]._per_test_data.items():
                # A test or bin the source does not have can't be carried.
                if not 0 <= hist_idx < len(dst_nodes[i]):
                    continue
                dst_idx = node_index[id(dst_nodes[i][hist_idx])]
                for bin_idx, count in bins.items():
                    if bin_idx in bin_map:
                        dst_db.record_test_association(
                            dst_idx, bin_map[bin_idx], count)
        dst_db._dfs_scope_cache = dst_db._scope_bin_base_cache = None

    @staticmethod
    def _copy_history_fields(dst_hn, src_hn):
        for getter, setter in _HISTORY_FIELDS:
            try:
                value = getattr(src_hn, getter)()
                if value is not None:
                    getattr(dst_hn, setter)(value)
            except UnimplError:
                pass  # not every backend stores every field
        try:
            for key, value in src_hn.getAttributes().items():
                dst_hn.setAttribute(key, value)
        except UnimplError:
            pass
