import { ByteReader, unsupportedVersion } from './byteReader.js';
import { MEMBER_COVERITEM_FLAGS } from './constants.js';

/**
 * Reads `coveritem_flags.bin`: flags by bin index, counted in scope tree order.
 * A bin that is not listed has the default flags of its type.
 */
export class CoverItemFlagsReader {
  read(buf: Uint8Array): Map<number, number> {
    const flags = new Map<number, number>();
    if (buf.length === 0) {
      return flags;
    }
    const reader = new ByteReader(buf, MEMBER_COVERITEM_FLAGS);
    const version = reader.varintNumber();
    if (version !== 1) {
      throw unsupportedVersion(MEMBER_COVERITEM_FLAGS, version);
    }
    const count = reader.varintNumber();
    let index = 0;
    for (let i = 0; i < count; i += 1) {
      index += reader.varintNumber();
      flags.set(index, reader.varintNumber());
    }
    return flags;
  }
}
