import { ByteReader, unsupportedVersion } from './byteReader.js';
import { MEMBER_MERGE_OPS, MEMBER_RUNS, MERGE_OP_MAX, MERGE_OP_SUM } from './constants.js';

/** One run of a file that holds several: `member` is the archive member with its counts. */
export interface RunEntry {
  runId: string;
  member: string;
}

/** Reads `runs.json`, the list of the runs a file holds. A file without it holds one run. */
export class RunsReader {
  read(buf: Uint8Array): RunEntry[] {
    if (buf.length === 0) {
      return [];
    }
    const table = JSON.parse(new TextDecoder().decode(buf)) as {
      version: number;
      runs?: { run_id: string; member: string }[];
    };
    if (table.version !== 1) {
      throw unsupportedVersion(MEMBER_RUNS, table.version);
    }
    return (table.runs ?? []).map((run) => ({ runId: run.run_id, member: run.member }));
  }
}

/**
 * Reads `merge_ops.bin`: how to combine the counts of a bin over several runs, by bin index.
 * A bin that is not listed is summed.
 */
export class MergeOpsReader {
  read(buf: Uint8Array): Map<number, number> {
    const ops = new Map<number, number>();
    if (buf.length === 0) {
      return ops;
    }
    const reader = new ByteReader(buf, MEMBER_MERGE_OPS);
    const version = reader.varintNumber();
    if (version !== 1) {
      throw unsupportedVersion(MEMBER_MERGE_OPS, version);
    }
    const count = reader.varintNumber();
    let index = 0;
    for (let i = 0; i < count; i += 1) {
      index += reader.varintNumber();
      const op = reader.varintNumber();
      if (op !== MERGE_OP_SUM && op !== MERGE_OP_MAX) {
        throw new Error(`Unknown operation ${op} in ${MEMBER_MERGE_OPS}: a newer @covsight/core is needed to read this file`);
      }
      ops.set(index, op);
    }
    return ops;
  }
}

/** Combines the counts of several runs, bin by bin. A run with fewer bins counts as 0 for the rest. */
export function mergeCounts(runs: Iterable<Iterable<bigint>>, ops: ReadonlyMap<number, number> = new Map()): bigint[] {
  const merged: bigint[] = [];
  for (const run of runs) {
    let index = 0;
    for (const count of run) {
      const before = merged[index] ?? 0n;
      if (ops.get(index) === MERGE_OP_MAX) {
        merged[index] = count > before ? count : before;
      } else {
        merged[index] = before + count;
      }
      index += 1;
    }
  }
  return merged;
}
