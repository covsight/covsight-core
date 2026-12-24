import { ByteReader } from './byteReader.js';
import { MEMBER_CONTRIB_DIR } from './constants.js';

/** The hits one test contributed to one bin. */
export interface BinHits {
  /**
   * Position of the bin in the file: the bins of a scope, in `coverItems()` order, then those of its children.
   * The scopes are visited in the order of `scopes(ScopeTypeT.ALL)`, starting at the top of the database.
   */
  bin: number;
  count: bigint;
}

/**
 * What each test contributed to each bin (`contrib/*`), by the test's position in the history.
 * The bytes are kept as stored and decoded when asked for: a large regression has many of them.
 */
export class TestHits {
  private readonly members = new Map<number, Uint8Array>();

  /** Archive members that can hold hits are named `contrib/<position in the history>.bin`. */
  static historyIndex(member: string): number | null {
    const match = member.startsWith(MEMBER_CONTRIB_DIR) ? /^(\d+)\.bin$/.exec(member.slice(MEMBER_CONTRIB_DIR.length)) : null;
    return match ? Number(match[1]) : null;
  }

  add(historyIndex: number, data: Uint8Array): void {
    this.members.set(historyIndex, data);
  }

  clear(): void {
    this.members.clear();
  }

  /** Positions in the history of the tests whose hits the file records; see `UCIS.historyNode()`. */
  tests(): number[] {
    return [...this.members.keys()].sort((a, b) => a - b);
  }

  /** The bins that one test hit, in ascending order. Empty when the file does not record them. */
  *hits(historyIndex: number): Generator<BinHits> {
    const data = this.members.get(historyIndex);
    if (!data) {
      return;
    }
    const reader = new ByteReader(data, `${MEMBER_CONTRIB_DIR}${historyIndex}.bin`);
    const entries = reader.varintNumber();
    let bin = 0;
    for (let i = 0; i < entries; i += 1) {
      bin += reader.varintNumber();
      yield { bin, count: reader.varint() };
    }
  }
}
