"""
NcdbMerger — merge one or more NCDB .cdb files into a target .cdb file.

Two merge paths:

  Same-schema fast merge (all sources share the same schema_hash):
    Counts arrays are added element-wise.  The scope tree and string
    table from the first source are reused verbatim.  This is O(bins)
    and requires no scope-tree parsing beyond reading the manifest.

  Cross-schema merge (schemas differ):
    Each source is loaded into memory via NcdbReader → MemUCIS.
    The existing generic DbMerger handles the structural union.
    The result is written as a new NCDB file via NcdbWriter.
    What this path leaves out is reported with MergeLossWarning.

History nodes from all sources are accumulated in the output.  A new
MERGE HistoryNode is appended to record the operation.

v2 binary history (if present in any source) is merged by the same-schema
path only; the cross-schema path leaves it out:
  - TestRegistry names/seeds are unioned; stable name_id remaps are computed
  - TestStatsTable counters are summed and derived scores recomputed
  - Bucket files are decoded, name_ids remapped, re-encoded and sealed
  - BucketIndex is rebuilt; run_ids are offset to keep them disjoint
  - ContribIndex entries are remapped and concatenated
  - SquashLog entries are concatenated (no run_id adjustment needed)
"""

import warnings
import zipfile
import json
import struct
import math
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from .ncdb_reader import NcdbReader
from .ncdb_writer import NcdbWriter
from .manifest import Manifest
from .counts import CountsReader, CountsWriter
from .history import HistoryWriter, HistoryReader
from .constants import (
    MEMBER_MANIFEST, MEMBER_STRINGS, MEMBER_SCOPE_TREE,
    MEMBER_COUNTS, MEMBER_HISTORY, MEMBER_SOURCES,
    MEMBER_TEST_REGISTRY, MEMBER_TEST_STATS,
    MEMBER_BUCKET_INDEX, MEMBER_CONTRIB_INDEX, MEMBER_SQUASH_LOG,
    HISTORY_BUCKET_DIR, HISTORY_FORMAT_V2,
    HIST_STATUS_OK, HIST_STATUS_FAIL,
    MEMBER_TESTPLAN, MEMBER_WAIVERS,
)
from covsight.core.ncdb._accel import add_uint32_arrays as _add_arrays, HAS_ACCEL as _HAS_ACCEL

from .constants import (
    MEMBER_ATTRS, MEMBER_TAGS, MEMBER_TOGGLE, MEMBER_FSM, MEMBER_CROSS,
    MEMBER_FORMAL, MEMBER_DESIGN_UNITS, MEMBER_PROPERTIES,
    MEMBER_COVERITEM_FLAGS, MEMBER_COVERITEM_SOURCES, MEMBER_COVERITEM_TYPES,
    MEMBER_ISSUES, MEMBER_ISSUES_META, MEMBER_ISSUES_HISTORY,
)
from .member_merge import (
    merge_attrs, merge_coveritem_flags, merge_formal, merge_tags,
    renumber_contrib,
)
from .merge_ops import (
    MEMBER_MERGE_OPS, MergeOpsReader, merge_counts as _merge_counts_typed,
)

from covsight.core.api import HistoryNodeKind
from covsight.core.mem.mem_history_node import MemHistoryNode


#: Members that describe the *shape* of the design.  The same-schema path is
#: entered only when every source shares a `schema_hash`, so these are
#: identical across sources and are copied from the first one.
_STRUCTURAL_MEMBERS = frozenset({
    MEMBER_TOGGLE, MEMBER_FSM, MEMBER_CROSS, MEMBER_DESIGN_UNITS,
    MEMBER_PROPERTIES, MEMBER_MERGE_OPS, MEMBER_COVERITEM_SOURCES,
    MEMBER_COVERITEM_TYPES,
    MEMBER_ISSUES, MEMBER_ISSUES_META, MEMBER_ISSUES_HISTORY,
})

#: Members that can legitimately differ between sources and must be combined.
#: `coveritem_flags` carries exclusions and waivers, so dropping it silently
#: changes closure numbers -- which is what the merge used to do.
_ANNOTATIONAL_MEMBERS = {
    MEMBER_TAGS: merge_tags,
    MEMBER_COVERITEM_FLAGS: merge_coveritem_flags,
    MEMBER_FORMAL: merge_formal,
}


def _merge_annotational(name: str, payloads: List[bytes]) -> bytes:
    """Combine one annotational member across sources.

    Short-circuits when every source carries byte-identical content, which is
    the normal case: runs of the same design share the same exclusions and
    tags. That matters for more than elegance -- ``coveritem_flags``
    is ~2.4 MB *uncompressed* on a 1.2M-bin design, so decoding and re-encoding
    it per source turned a 1.9 s merge into 6.6 s. Only genuinely divergent
    annotations pay the full merge.
    """
    first = payloads[0]
    if all(payload == first for payload in payloads[1:]):
        return first
    return _ANNOTATIONAL_MEMBERS[name](payloads)


class SchemaDriftWarning(UserWarning):
    """The sources disagree on schema, so the slow merge path was taken."""


class MergeLossWarning(UserWarning):
    """The merged database leaves out something the sources have.

    Not a :class:`SchemaDriftWarning`, so that silencing the message about the
    slow path does not hide this one.
    """


class SchemaMismatch(ValueError):
    """The sources disagree on schema and the caller disallowed the fallback."""


def _shorten(items: List[str], limit: int, sep: str) -> str:
    """Join *items*; past *limit*, say how many more there are."""
    shown = sep.join(items[:limit])
    more = len(items) - limit
    return shown if more <= 0 else "%s%sand %d more" % (shown, sep, more)


def _count(n: int, noun: str) -> str:
    return "%d %s%s" % (n, noun, "" if n == 1 else "s")


def _per_source(found: List[Tuple[str, str]]) -> str:
    """``a.cdb: W-1; b.cdb: W-2`` for (path, what it has) pairs."""
    return _shorten(["%s: %s" % pair for pair in found], 10, "; ")


class NcdbMerger:
    """Merge N NCDB source files into a single NCDB target file."""

    def merge(self, sources: List[str], target: str,
              allow_cross_schema: bool = True) -> None:
        """Merge *sources* into *target*.

        Args:
            sources: List of input .cdb (NCDB) file paths.
            target:  Output .cdb file path (will be overwritten).
            allow_cross_schema: Permit the slow fallback when the sources do
                not share a ``schema_hash``.  Pass False to make a
                differing-schema merge an error instead -- useful in a
                regression flow, where every run is the same design and drift
                means something is wrong.

        Raises:
            SchemaMismatch: If the schemas differ and *allow_cross_schema* is
                False.

        Note:
            When schemas differ, merging falls back to rebuilding the whole
            object graph, which is roughly two orders of magnitude slower
            (measured 129.7 s against 1.9 s for 16 runs of a 1.2M-bin design).
            The fallback warns rather than degrading silently.

            It also keeps less.  A merge of different designs leaves out the
            waivers (also when all sources have the same ones), testplans that
            differ, formal results, attributes of the database itself, the
            recorded test runs, issues, and the exclusion of a bin that the
            first source with that bin does not exclude.  Each kind of loss
            gives one :class:`MergeLossWarning` that names the databases.
            Testplans that differ are left out, with that warning, when the
            schemas match too, unless they have the same ``source_file``.
        """
        if not sources:
            raise ValueError("No source files provided")

        # Read manifests to determine merge path
        manifests = [self._read_manifest(s) for s in sources]
        hashes = [m.schema_hash for m in manifests]

        all_same = len(set(hashes)) == 1 and self._names_agree(sources, hashes)

        if all_same:
            self._merge_same_schema(sources, manifests, target)
        else:
            distinct = len(set(hashes))
            message = (
                "NCDB merge: sources do not share a schema_hash (%d distinct "
                "schemas across %d files), so the slow cross-schema path is "
                "used -- it rebuilds the full object graph and is ~2 orders of "
                "magnitude slower. This usually means the design changed "
                "between runs." % (distinct, len(sources)))
            if not allow_cross_schema:
                raise SchemaMismatch(message)
            warnings.warn(message, SchemaDriftWarning, stacklevel=2)
            self._merge_cross_schema(sources, target)

    @staticmethod
    def _names_agree(sources: List[str], hashes: List[str]) -> bool:
        """Guard the fast path against the v1 ``schema_hash`` blind spot.

        A ``sha256v2:`` hash already covers ``strings.bin``, so equal v2 hashes
        are sufficient and this returns immediately.

        Any other hash -- a ``sha256:`` v1 hash, an empty one, or an unknown
        form -- is treated as unverified.  A v1 hash digests ``scope_tree.bin``
        alone -- and that
        member stores string-table *references*, not strings.  Two unrelated
        designs with the same shape hash identically under v1, so taking the
        fast path on that basis adds one design's counts into the other's bins
        and reports the total under the first source's names.  Databases
        written before the v2 hash, and those written by implementations that
        still emit v1, carry exactly that ambiguity, so for them the names are
        compared directly.

        The comparison is byte-level on the serialized string table, which is
        cheap next to the merge itself and exact: the fast path stays available
        for legacy files that really are the same design.
        """
        if hashes and hashes[0].startswith("sha256v2:"):
            return True
        first = None
        for path in sources:
            with zipfile.ZipFile(path, "r") as zf:
                strings = zf.read(MEMBER_STRINGS)
            if first is None:
                first = strings
            elif strings != first:
                return False
        return True

    # ── Same-schema fast path ─────────────────────────────────────────────

    def _merge_same_schema(self, sources, manifests, target):
        """Element-wise counts addition; reuse scope tree from first source."""
        # Load counts from all sources and add them
        all_counts = [self._read_counts(s) for s in sources]
        n = len(all_counts[0])
        for counts in all_counts:
            if len(counts) != n:
                raise ValueError(
                    f"Count array length mismatch: expected {n}, got {len(counts)}")

        # One pass over the sources for everything that is not counts or
        # history: contributions, the annotational members, and the merge-op
        # table.  Opening each archive once matters -- this is the hot path.
        per_source_contrib, annotational, merge_ops_payloads, attrs = \
            self._scan_sources(sources)

        # Not every bin is additive: a peak-active count is a high-water mark.
        # `merge_ops.bin` lists the exceptions, so this stays type-aware
        # without decoding the scope tree.  Absent (the common case) means
        # everything sums.
        ops = {}
        for payload in merge_ops_payloads:
            ops.update(MergeOpsReader().deserialize(payload))
        if ops:
            merged_counts = _merge_counts_typed(all_counts, ops)
        elif _HAS_ACCEL and len(all_counts) == 2:
            # For two-source merges use the C element-wise adder
            merged_counts = _add_arrays(all_counts[0], all_counts[1])
        else:
            merged_counts = list(map(sum, zip(*all_counts)))

        # Gather all history nodes from all sources, recording where each
        # source's nodes land so its contributions can follow them.
        all_history = []
        history_offsets = []
        history_kinds = []
        for s in sources:
            nodes = self._read_history(s)
            history_offsets.append(len(all_history))
            history_kinds.append(
                [HistoryNodeKind(node.getKind()).name for node in nodes])
            all_history.extend(nodes)

        # Add a MERGE history node
        merge_node = self._make_merge_node(target, sources)
        all_history.append(merge_node)

        # Build new manifest using first source's schema data
        first_manifest = manifests[0]

        # Determine if any source has v2 binary history
        any_v2 = any(m.history_format == HISTORY_FORMAT_V2 for m in manifests)
        history_format = HISTORY_FORMAT_V2 if any_v2 else first_manifest.history_format

        new_manifest = Manifest(
            format=first_manifest.format,
            version=first_manifest.version,
            ucis_version=first_manifest.ucis_version,
            created=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            path_separator=first_manifest.path_separator,
            scope_count=first_manifest.scope_count,
            coveritem_count=n,
            test_count=sum(1 for h in all_history
                           if h.getKind() == HistoryNodeKind.TEST),
            total_hits=sum(merged_counts),
            covered_bins=sum(1 for c in merged_counts if c > 0),
            schema_hash=first_manifest.schema_hash,
            generator=first_manifest.generator,
            history_format=history_format,
        )

        # Read schema members verbatim from first source.  The same-schema
        # path is only entered when every source shares a `schema_hash`, so
        # these are identical by construction.
        with zipfile.ZipFile(sources[0], "r") as zf:
            strings_bytes    = zf.read(MEMBER_STRINGS)
            scope_tree_bytes = zf.read(MEMBER_SCOPE_TREE)
            sources_bytes    = zf.read(MEMBER_SOURCES)
            structural_members = {
                name: zf.read(name) for name in zf.namelist()
                if name in _STRUCTURAL_MEMBERS
            }

        # Contributions are named by history index, and every single-run
        # database numbers its history from zero -- so without renumbering the
        # members collide and one run's coverage is read back under another
        # run's test name.
        contrib_members_all = renumber_contrib(per_source_contrib,
                                               history_offsets)

        # Annotational and measured members that must be combined rather than
        # copied.  Dropping these (the previous behaviour) silently lost
        # exclusions, waivers, tags, attributes and formal results.
        merged_members: Dict[str, bytes] = dict(structural_members)
        for name, payloads in annotational.items():
            if not payloads:
                continue
            merged = _merge_annotational(name, payloads)
            if merged:
                merged_members[name] = merged
        attrs_bytes = merge_attrs(attrs, history_kinds)
        if attrs_bytes:
            merged_members[MEMBER_ATTRS] = attrs_bytes

        counts_bytes  = CountsWriter().serialize(merged_counts)
        history_bytes = HistoryWriter().serialize(all_history)

        # Merge v2 binary history if present in any source
        v2_members: Dict[str, bytes] = {}
        if any_v2:
            v2_members = self._merge_v2_history(sources, manifests)

        # Merge testplan and waivers
        testplan_bytes = self._merge_testplans(sources)
        waivers_bytes  = self._merge_waivers(sources)

        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(MEMBER_MANIFEST,   new_manifest.serialize())
            zf.writestr(MEMBER_STRINGS,    strings_bytes)
            zf.writestr(MEMBER_SCOPE_TREE, scope_tree_bytes)
            zf.writestr(MEMBER_COUNTS,     counts_bytes)
            zf.writestr(MEMBER_HISTORY,    history_bytes)
            zf.writestr(MEMBER_SOURCES,    sources_bytes)
            for member_name in sorted(merged_members):
                zf.writestr(member_name, merged_members[member_name])
            for member_name, member_bytes in contrib_members_all.items():
                zf.writestr(member_name, member_bytes)
            for member_name, member_bytes in v2_members.items():
                zf.writestr(member_name, member_bytes,
                            compress_type=zipfile.ZIP_STORED)
            if testplan_bytes:
                zf.writestr(MEMBER_TESTPLAN, testplan_bytes)
            if waivers_bytes:
                zf.writestr(MEMBER_WAIVERS, waivers_bytes)

    def _scan_sources(self, sources):
        """One pass per source archive for everything but counts and history.

        Returns ``(per_source_contrib, annotational, merge_ops_payloads,
        attrs)``; ``attrs`` has one payload per source, empty if it has none.
        Kept to a single ``ZipFile`` open per source: this runs on the fast
        path, and re-opening each archive per member class showed up
        immediately on a 1.2M-bin design.
        """
        per_source_contrib: List[Dict[str, bytes]] = []
        annotational: Dict[str, List[bytes]] = {name: [] for name
                                                in _ANNOTATIONAL_MEMBERS}
        merge_ops_payloads: List[bytes] = []
        attrs: List[bytes] = []

        for src in sources:
            with zipfile.ZipFile(src, "r") as zf:
                names = zf.namelist()
                per_source_contrib.append({
                    n_member: zf.read(n_member) for n_member in names
                    if n_member.startswith("contrib/")
                })
                for name in _ANNOTATIONAL_MEMBERS:
                    if name in names:
                        annotational[name].append(zf.read(name))
                attrs.append(zf.read(MEMBER_ATTRS)
                             if MEMBER_ATTRS in names else b"")
                if MEMBER_MERGE_OPS in names:
                    merge_ops_payloads.append(zf.read(MEMBER_MERGE_OPS))

        return per_source_contrib, annotational, merge_ops_payloads, attrs

    # ── Cross-schema fallback ─────────────────────────────────────────────

    def _merge_cross_schema(self, sources, target):
        """Load all sources into MemUCIS and use generic DbMerger."""
        from covsight.core.merge.db_merger import DbMerger
        from covsight.core.mem.mem_ucis import MemUCIS
        from .testplan import Testplan

        dbs = [NcdbReader().read(s) for s in sources]
        out_db = MemUCIS()

        # Copies the history nodes too
        merger = DbMerger()
        merger.merge(out_db, dbs)

        # Add MERGE node
        merge_node = self._make_merge_node(target, sources)
        out_db.createHistoryNode(
            None,
            merge_node.getLogicalName(),
            merge_node.getPhysicalName(),
            merge_node.getKind(),
        )

        testplan_bytes = self._merge_testplans(sources, identical_only=True)
        if testplan_bytes is not None:
            out_db._testplan = Testplan.from_bytes(testplan_bytes)

        for message in self._cross_schema_losses(
                sources, dbs, merger.lost_exclusions):
            warnings.warn(message, MergeLossWarning, stacklevel=3)

        NcdbWriter().write(out_db, target)

        for db in dbs:
            db.close()

    def _cross_schema_losses(self, sources, dbs, lost_exclusions) -> List[str]:
        """One message per kind of data that the cross-schema path leaves out.

        Testplans are not among them: `_merge_testplans` reports those.
        """
        still = "The source databases still have them."
        waivers = [[w.id for w in db._waivers.waivers]
                   if getattr(db, "_waivers", None) else [] for db in dbs]
        attributes = [sorted(db.getAttributes()) for db in dbs]
        issues = [[i.id for i in db._issues.issues()]
                  if getattr(db, "_issues", None) else [] for db in dbs]

        def _total(lists, noun):
            return _count(sum(map(len, lists)), noun)

        def _ids(ids):
            return _shorten([i or "(no id)" for i in ids], 5, ", ")

        def _bins(n):
            return _count(n, "bin")

        # (what is lost, how much per source, how to say it, what to do)
        losses = (
            (_total(waivers, "waiver"), waivers, _ids,
             "Bins they cover count as not hit. To apply waivers to the merged "
             "database, pass a waiver file to the command that reads it, such "
             "as 'covsight show gaps --waivers FILE'."),
            ("exclusions", lost_exclusions, _bins,
             "These bins count again, because the first database that has them "
             "does not exclude them."),
            ("formal results",
             [len(getattr(db, "_formal_data", None) or ()) for db in dbs],
             _bins, still),
            (_total(attributes, "database attribute"), attributes, _ids, still),
            ("the recorded test runs",
             [self._recorded_runs(src) for src in sources],
             lambda n: _count(n, "run"), still),
            (_total(issues, "issue"), issues, _ids, still),
        )
        return [
            "Merging databases of different designs leaves out %s (%s). %s" % (
                what,
                _per_source([(src, describe(x))
                             for src, x in zip(sources, per_source) if x]),
                advice)
            for what, per_source, describe, advice in losses
            if any(per_source)]

    def _recorded_runs(self, path: str) -> int:
        """How many test runs the v2 history of *path* records."""
        from .test_stats import TestStatsTable
        if self._read_manifest(path).history_format != HISTORY_FORMAT_V2:
            return 0
        with zipfile.ZipFile(path, "r") as zf:
            if MEMBER_TEST_STATS not in zf.namelist():
                return 0
            stats = TestStatsTable.deserialize(zf.read(MEMBER_TEST_STATS))
        return sum(entry.total_runs for entry in stats._entries)

    # ── v2 binary history merge ───────────────────────────────────────────

    def _merge_v2_history(self, sources: List[str],
                          manifests: List[Manifest]) -> Dict[str, bytes]:
        """Merge v2 binary history from all sources; return member-name → bytes."""
        from .test_registry import TestRegistry
        from .test_stats import TestStatsTable, TestStatsEntry
        from .bucket_index import BucketIndex
        from .contrib_index import ContribIndex, POLICY_PASS_ONLY
        from .squash_log import SquashLog
        from .history_buckets import BucketWriter, BucketReader

        # --- Step 1: load per-source v2 state ---
        src_states = []
        for src, mf in zip(sources, manifests):
            if mf.history_format == HISTORY_FORMAT_V2:
                src_states.append(self._read_v2_state(src))
            else:
                # Source has no v2 history — use empty state
                src_states.append({
                    'registry': TestRegistry(),
                    'stats': TestStatsTable(),
                    'bucket_index': BucketIndex(),
                    'buckets': {},   # seq → compressed_bytes
                    'contrib_index': ContribIndex(merge_policy=POLICY_PASS_ONLY),
                    'squash_log': SquashLog(),
                })

        # --- Step 2: build merged registry (union of all names/seeds) ---
        # Two-pass approach: first insert ALL names/seeds so the sorted order
        # is final, then recompute remaps against the stable merged registry.
        merged_reg = TestRegistry()

        # Pass 1: insert all names and seeds to finalise the merged registry
        for state in src_states:
            reg = state['registry']
            for name in reg._names:
                merged_reg.lookup_name_id(name)
            for seed in reg._seeds:
                merged_reg.lookup_seed_id(seed)

        # Pass 2: build per-source remaps against the now-stable merged registry
        name_remaps: List[Dict[int, int]] = []
        seed_remaps: List[Dict[int, int]] = []
        for state in src_states:
            reg = state['registry']
            n_remap: Dict[int, int] = {
                old_id: merged_reg._name_to_id[name]
                for old_id, name in enumerate(reg._names)
            }
            s_remap: Dict[int, int] = {
                old_id: merged_reg._seed_to_id[seed]
                for old_id, seed in enumerate(reg._seeds)
            }
            name_remaps.append(n_remap)
            seed_remaps.append(s_remap)

        # --- Step 3: compute run_id offsets (disjoint run_id ranges) ---
        run_id_offsets: List[int] = []
        offset = 0
        for state in src_states:
            run_id_offsets.append(offset)
            offset += state['registry'].next_run_id
        # Advance the merged registry's counter
        for _ in range(offset):
            merged_reg.assign_run_id()

        # --- Step 4: merge TestStatsTable ---
        from .test_stats import TestStatsEntry as _TSEntry
        merged_stats = TestStatsTable()
        # Ensure enough slots
        for _ in range(merged_reg.num_names):
            merged_stats._entries.append(
                _TSEntry(name_id=len(merged_stats._entries)))

        for src_idx, state in enumerate(src_states):
            n_remap = name_remaps[src_idx]
            src_stats = state['stats']
            for old_id, src_entry in enumerate(src_stats._entries):
                if src_entry.total_runs == 0:
                    continue
                new_id = n_remap.get(old_id, old_id)
                _merge_stats_entry(merged_stats._entries[new_id], src_entry, new_id)

        # --- Step 5: merge bucket files ---
        merged_buckets: Dict[int, bytes] = {}
        merged_bidx = BucketIndex()
        new_seq = 0

        for src_idx, state in enumerate(src_states):
            n_remap = name_remaps[src_idx]
            s_remap = seed_remaps[src_idx]
            rid_offset = run_id_offsets[src_idx]
            src_bidx = state['bucket_index']

            for bidx_entry in src_bidx._entries:
                old_seq = bidx_entry.bucket_seq
                compressed = state['buckets'].get(old_seq)
                if compressed is None:
                    continue
                # Remap name_ids in bucket if registry changed
                if n_remap or s_remap:
                    compressed = _remap_bucket(compressed, n_remap, s_remap)
                merged_buckets[new_seq] = compressed
                # Remap name_ids in the index entry
                min_nid = n_remap.get(bidx_entry.min_name_id, bidx_entry.min_name_id)
                max_nid = n_remap.get(bidx_entry.max_name_id, bidx_entry.max_name_id)
                merged_bidx.add_bucket(
                    new_seq, bidx_entry.ts_start, bidx_entry.ts_end,
                    bidx_entry.num_records, bidx_entry.fail_count,
                    min(min_nid, max_nid), max(min_nid, max_nid),
                )
                new_seq += 1

        # --- Step 6: merge ContribIndex ---
        merged_cidx = ContribIndex(merge_policy=POLICY_PASS_ONLY)
        for src_idx, state in enumerate(src_states):
            n_remap = name_remaps[src_idx]
            rid_offset = run_id_offsets[src_idx]
            ci = state['contrib_index']
            for entry in ci._entries:
                merged_cidx.add_entry(
                    run_id=entry.run_id + rid_offset,
                    name_id=n_remap.get(entry.name_id, entry.name_id),
                    status=entry.status,
                    flags=entry.flags,
                )
            # Advance watermark
            if ci.squash_watermark > 0:
                merged_cidx.set_squash_watermark(
                    max(merged_cidx.squash_watermark,
                        ci.squash_watermark + rid_offset))

        # --- Step 7: merge SquashLog (append-only, no run_id adjustment) ---
        merged_slog = SquashLog()
        for state in src_states:
            for entry in state['squash_log'].entries():
                merged_slog.append(
                    ts=entry.ts, policy=entry.policy,
                    from_run=entry.from_run, to_run=entry.to_run,
                    num_runs=entry.num_runs, pass_runs=entry.pass_runs,
                )

        # --- Assemble output members ---
        result: Dict[str, bytes] = {}
        result[MEMBER_TEST_REGISTRY] = merged_reg.serialize()
        result[MEMBER_TEST_STATS]    = merged_stats.serialize()
        result[MEMBER_BUCKET_INDEX]  = merged_bidx.serialize()
        result[MEMBER_CONTRIB_INDEX] = merged_cidx.serialize()
        result[MEMBER_SQUASH_LOG]    = merged_slog.serialize()
        for seq, data in merged_buckets.items():
            result[f"{HISTORY_BUCKET_DIR}{seq:06d}.bin"] = data

        return result

    def _read_v2_state(self, path: str) -> dict:
        """Read all v2 binary history members from a .cdb ZIP."""
        from .test_registry import TestRegistry
        from .test_stats import TestStatsTable
        from .bucket_index import BucketIndex
        from .contrib_index import ContribIndex, POLICY_PASS_ONLY
        from .squash_log import SquashLog

        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()

            def _read(member):
                return zf.read(member) if member in names else b''

            reg_data   = _read(MEMBER_TEST_REGISTRY)
            stats_data = _read(MEMBER_TEST_STATS)
            bidx_data  = _read(MEMBER_BUCKET_INDEX)
            cidx_data  = _read(MEMBER_CONTRIB_INDEX)
            slog_data  = _read(MEMBER_SQUASH_LOG)

            # Read all bucket files: history/NNNNNN.bin (not the index)
            buckets: Dict[int, bytes] = {}
            for n in names:
                if (n.startswith(HISTORY_BUCKET_DIR) and n.endswith(".bin")
                        and n != MEMBER_BUCKET_INDEX):
                    basename = n[len(HISTORY_BUCKET_DIR):]
                    try:
                        seq = int(basename.split(".")[0])
                        buckets[seq] = zf.read(n)
                    except ValueError:
                        pass

        return {
            'registry':     TestRegistry.deserialize(reg_data) if reg_data else TestRegistry(),
            'stats':        TestStatsTable.deserialize(stats_data) if stats_data else TestStatsTable(),
            'bucket_index': BucketIndex.deserialize(bidx_data) if bidx_data else BucketIndex(),
            'buckets':      buckets,
            'contrib_index': (ContribIndex.deserialize(cidx_data) if cidx_data
                              else ContribIndex(merge_policy=POLICY_PASS_ONLY)),
            'squash_log':   SquashLog.deserialize(slog_data) if slog_data else SquashLog(),
        }

    # ── Helpers ───────────────────────────────────────────────────────────

    def _merge_testplans(self, sources: list, identical_only: bool = False):
        """Return merged testplan bytes, or None if sources disagree.

        Strategy:
        1. If no source has a testplan → return None.
        2. If all testplans are identical apart from ``source_file`` and
           ``import_timestamp`` → return the most recently imported one.
        3. If they differ but share the same ``source_file`` → return the most
           recently imported one, unless *identical_only* is set.
        4. Otherwise → emit a warning and return None (incompatible plans).

        *identical_only* is for sources of different designs, where an equal
        ``source_file`` does not mean two versions of one plan.
        """
        import json as _json
        newest = None         # (import_timestamp, raw_bytes)
        contents = []         # distinct plans, without the two keys above
        source_files = []     # distinct, in source order
        found = []            # (database, its plan's source_file)
        for src in sources:
            with zipfile.ZipFile(src, "r") as zf:
                if MEMBER_TESTPLAN not in zf.namelist():
                    continue
                raw = zf.read(MEMBER_TESTPLAN)
            content = _json.loads(raw)
            source_file = content.pop("source_file", "")
            timestamp = content.pop("import_timestamp", "")
            found.append((src, source_file or "a plan without a file name"))
            if newest is None or timestamp > newest[0]:
                newest = (timestamp, raw)
            if content not in contents:
                contents.append(content)
            if source_file not in source_files:
                source_files.append(source_file)
        if newest is None:
            return None
        if len(contents) == 1 or (len(source_files) == 1 and not identical_only):
            return newest[1]
        warnings.warn(
            "Merging databases with different testplans leaves the testplan "
            "out (%s). To judge the merged database by a plan, name the plan: "
            "'covsight testplan closure --testplan PATH'." % _per_source(found),
            MergeLossWarning, stacklevel=4,
        )
        return None

    def _merge_waivers(self, sources: list):
        """Return merged waivers bytes (union of all unique waiver ids).

        Waivers from all sources are combined; if two sources have a waiver
        with the same id, the one with the most recent ``approved_at`` wins.
        Returns None if no source has waivers.
        """
        import json as _json
        merged: dict = {}   # id → waiver dict
        any_found = False
        for src in sources:
            with zipfile.ZipFile(src, "r") as zf:
                if MEMBER_WAIVERS not in zf.namelist():
                    continue
                any_found = True
                raw = zf.read(MEMBER_WAIVERS)
                d = _json.loads(raw)
                for w in d.get("waivers", []):
                    wid = w.get("id", "")
                    existing = merged.get(wid)
                    if existing is None or w.get("approved_at", "") > existing.get("approved_at", ""):
                        merged[wid] = w
        if not any_found:
            return None
        out = {"format_version": 1, "waivers": list(merged.values())}
        return _json.dumps(out, separators=(',', ':')).encode()

    def _read_manifest(self, path: str) -> Manifest:
        with zipfile.ZipFile(path, "r") as zf:
            return Manifest.from_bytes(zf.read(MEMBER_MANIFEST))

    def _read_counts(self, path: str) -> list:
        with zipfile.ZipFile(path, "r") as zf:
            return CountsReader().deserialize(zf.read(MEMBER_COUNTS))

    def _read_history(self, path: str) -> list:
        with zipfile.ZipFile(path, "r") as zf:
            return HistoryReader().deserialize(zf.read(MEMBER_HISTORY))

    def _make_merge_node(self, target: str, sources: List[str]) -> MemHistoryNode:
        node = MemHistoryNode(
            parent=None,
            logicalname=target,
            physicalname=target,
            kind=HistoryNodeKind.MERGE,
        )
        node.setDate(int(datetime.now(timezone.utc).timestamp()))
        node.setToolCategory("ncdb-merger")
        node.setComment(f"Merged from: {', '.join(sources)}")
        return node


# ── Module-level helpers ──────────────────────────────────────────────────


def _merge_stats_entry(dst, src, new_name_id: int) -> None:
    """Accumulate *src* TestStatsEntry into *dst* in place."""
    dst.name_id = new_name_id

    if src.first_ts > 0 and (dst.first_ts == 0 or src.first_ts < dst.first_ts):
        dst.first_ts = src.first_ts
    dst.last_ts = max(dst.last_ts, src.last_ts)
    dst.last_green_ts = max(dst.last_green_ts, src.last_green_ts)

    prev_total = dst.total_runs
    dst.total_runs       += src.total_runs
    dst.pass_count       += src.pass_count
    dst.fail_count       += src.fail_count
    dst.error_count      += src.error_count
    dst.transition_count += src.transition_count

    # Welford merge: combine two running means and M2 accumulators (Chan's formula)
    if src.total_runs > 0 and dst.total_runs > 0:
        n_a, n_b = prev_total, src.total_runs
        n_ab = n_a + n_b
        if n_ab > 0:
            delta = src.mean_cpu_time - dst.mean_cpu_time
            dst.mean_cpu_time = (n_a * dst.mean_cpu_time + n_b * src.mean_cpu_time) / n_ab
            dst.m2_cpu_time   = (dst.m2_cpu_time + src.m2_cpu_time
                                 + delta * delta * n_a * n_b / n_ab)

    # Recompute derived scores from accumulated counters
    if dst.total_runs > 0:
        dst.flake_score = dst.transition_count / max(dst.total_runs - 1, 1)
        dst.fail_rate   = dst.fail_count / dst.total_runs
    else:
        dst.flake_score = 0.0
        dst.fail_rate   = 0.0

    pass_rate = dst.pass_count / dst.total_runs if dst.total_runs else 1.0
    stability = 1.0 - dst.flake_score
    speed = max(0.0, 1.0 - dst.mean_cpu_time / 3600.0) if dst.mean_cpu_time > 0 else 1.0
    dst.grade_score = pass_rate * stability * speed

    # Take worst-case streak (most negative or most positive)
    if abs(src.streak) > abs(dst.streak):
        dst.streak = src.streak

    # Take max CUSUM
    dst.cusum_value = max(dst.cusum_value, src.cusum_value)
    dst.total_seeds_seen = max(dst.total_seeds_seen, src.total_seeds_seen)


def _remap_bucket(compressed: bytes, n_remap: Dict[int, int],
                  s_remap: Dict[int, int]) -> bytes:
    """Decode a compressed bucket, remap name_ids and seed_ids, re-encode.

    If neither remap changes any ID, the original compressed bytes are
    returned unchanged to avoid redundant work.
    """
    from .history_buckets import BucketReader, BucketWriter

    reader = BucketReader(compressed)
    all_recs = list(reader.all_records())

    # Check if any remapping is actually needed
    needs_remap = any(
        n_remap.get(r.name_id, r.name_id) != r.name_id
        or s_remap.get(r.seed_id, r.seed_id) != r.seed_id
        for r in all_recs
    )
    if not needs_remap:
        return compressed

    writer = BucketWriter()
    # Sort by (new_name_id, ts) for correct columnar layout
    remapped = sorted(
        all_recs,
        key=lambda r: (n_remap.get(r.name_id, r.name_id), r.ts),
    )
    for rec in remapped:
        writer.add(
            name_id=n_remap.get(rec.name_id, rec.name_id),
            seed_id=s_remap.get(rec.seed_id, rec.seed_id),
            ts=rec.ts,
            status=rec.status,
            flags=rec.flags,
        )
    return writer.seal(use_lzma=True)

