import { ByteReader, unsupportedVersion } from './byteReader.js';
import { MEMBER_COVERITEM_TYPES } from './constants.js';

/** Bins `start` up to but not including `end`, counted in scope tree order, that share these values. */
export interface CoverItemTypeRun {
  start: number;
  end: number;
  coverType: number;
  atLeast: bigint;
  goal: bigint;
}

/** Reads `coveritem_types.bin`: the bins whose type, "at least" or goal differs from what the scope tree gives them. */
export class CoverItemTypesReader {
  read(buf: Uint8Array): CoverItemTypeRun[] {
    if (buf.length === 0) {
      return [];
    }
    const reader = new ByteReader(buf, MEMBER_COVERITEM_TYPES);
    const version = reader.varintNumber();
    if (version !== 1) {
      throw unsupportedVersion(MEMBER_COVERITEM_TYPES, version);
    }
    const count = reader.varintNumber();
    const runs: CoverItemTypeRun[] = [];
    let previousEnd = 0;
    for (let i = 0; i < count; i += 1) {
      const start = previousEnd + reader.varintNumber();
      const end = start + reader.varintNumber();
      runs.push({ start, end, coverType: reader.varintNumber(), atLeast: reader.varint(), goal: reader.varint() });
      previousEnd = end;
    }
    return runs;
  }
}
