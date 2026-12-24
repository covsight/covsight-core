import type { HistoryNode } from '../api/HistoryNode.js';
import { HistoryNodeKind } from '../api/enums/HistoryNodeKind.js';
import type { MemUCIS } from '../mem/MemUCIS.js';
import { ByteReader, hasMagic } from './byteReader.js';
import { MEMBER_ATTRS } from './constants.js';

interface Entry {
  idx: number;
  /** `idx` counts the nodes of this kind only, or all nodes for `ALL`. */
  kind?: string;
  attrs?: Record<string, unknown>;
}

const MAGIC = 'NATR';

/** Reads the attributes of the tests from `attrs.bin`. Those of scopes and bins are skipped. */
export class TestAttributesReader {
  read(data: Uint8Array, db: MemUCIS): void {
    if (data.length === 0) {
      return;
    }
    const all = Array.from({ length: db.numHistoryNodes() }, (_, i) => db.historyNode(i));
    const nodes: Record<string, HistoryNode[]> = {
      ALL: all,
      TEST: all.filter((node) => node.kind === HistoryNodeKind.TEST),
      MERGE: all.filter((node) => node.kind === HistoryNodeKind.MERGE),
    };
    for (const { idx, kind, attrs } of hasMagic(data, MAGIC) ? readBinary(data) : readJson(data)) {
      const node = nodes[kind ?? 'TEST']?.[idx];
      for (const [key, value] of Object.entries(attrs ?? {})) {
        node?.attributes.set(key, value);
      }
    }
  }
}

function readJson(data: Uint8Array): Entry[] {
  // Python writes numbers that JSON does not have; a string is matched first, and kept.
  const text = new TextDecoder()
    .decode(data)
    .replace(/"(?:[^"\\]|\\.)*"|-?\b(?:NaN|Infinity)\b/g, (part) => (part.startsWith('"') ? part : 'null'));
  const payload = JSON.parse(text) as { version?: number; history?: Entry[] };
  return (payload.version ?? 1) === 1 ? [] : (payload.history ?? []);
}

/** The binary form is written by the C library. */
function readBinary(data: Uint8Array): Entry[] {
  const reader = new ByteReader(data, MEMBER_ATTRS);
  reader.skip(MAGIC.length);
  if (reader.u8() !== 1) {
    return []; // as the Python library does
  }
  const list = <T>(read: () => T): T[] => Array.from({ length: reader.varintNumber() }, read);
  const table = (): Record<string, unknown> => Object.fromEntries(list(() => [reader.string(), readValue(reader)]));
  table(); // of the database
  list(() => [reader.varint(), table()]); // of scopes
  list(() => [reader.varint(), reader.varint(), table()]); // of bins
  return list(() => ({ idx: reader.varintNumber(), kind: 'ALL', attrs: table() }));
}

function readValue(reader: ByteReader): unknown {
  const type = reader.u8();
  switch (type) {
    case 1: // int32
    case 2: { // int64
      const raw = reader.varint();
      return Number((raw >> 1n) ^ -(raw & 1n));
    }
    case 3:
      return reader.f32();
    case 4:
      return reader.f64();
    case 5:
      return reader.string();
    case 6:
      return reader.bytes(reader.varintNumber());
    default:
      throw new Error(`Unknown attribute type ${type} in ${MEMBER_ATTRS}`);
  }
}
