import { ByteReader, unsupportedVersion } from './byteReader.js';
import { MEMBER_TEST_REGISTRY, MEMBER_TEST_STATS } from './constants.js';

/** How often a test of a regression kept over time was run, and how that ended. */
export interface RunStats {
  name: string;
  totalRuns: number;
  passCount: number;
  failCount: number;
  errorCount: number;
}

const REGISTRY_MAGIC = 0x54535452;
const STATS_MAGIC = 0x54535441;
/** Bytes of a statistics record after its first four numbers. */
const STATS_REST = 72 - 4 * 4;

/** Reads `test_registry.bin`, the test names, with `test_stats.bin`, a record for each. */
export class RunStatsReader {
  read(registry: Uint8Array, stats: Uint8Array): RunStats[] {
    const names = readNames(registry);
    const reader = open(stats, MEMBER_TEST_STATS, STATS_MAGIC);
    const count = reader.u32();
    const result: RunStats[] = [];
    for (let i = 0; i < count; i += 1) {
      const [totalRuns, passCount, failCount, errorCount] = [reader.u32(), reader.u32(), reader.u32(), reader.u32()];
      reader.skip(STATS_REST);
      const name = names[i];
      if (name !== undefined) {
        result.push({ name, totalRuns, passCount, failCount, errorCount });
      }
    }
    return result;
  }
}

function readNames(data: Uint8Array): string[] {
  const reader = open(data, MEMBER_TEST_REGISTRY, REGISTRY_MAGIC);
  reader.u32(); // next run id
  const count = reader.u32();
  const seeds = reader.u32();
  const offsets = Array.from({ length: count }, () => reader.u32());
  reader.skip(4 * seeds);
  const heap = reader.rest();
  return offsets.map((start) => {
    const end = heap.indexOf(0, start);
    if (end < 0) {
      throw new Error(`${MEMBER_TEST_REGISTRY} is truncated`);
    }
    return new TextDecoder().decode(heap.subarray(start, end));
  });
}

function open(data: Uint8Array, member: string, magic: number): ByteReader {
  const reader = new ByteReader(data, member);
  if (reader.u32() !== magic) {
    throw new Error(`${member} does not start as expected`);
  }
  const version = reader.u8();
  if (version !== 1) {
    throw unsupportedVersion(member, version);
  }
  return reader;
}
