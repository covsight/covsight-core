import { TestData } from '../api/TestData.js';
import { HistoryNodeKind } from '../api/enums/HistoryNodeKind.js';
import { TestStatusT } from '../api/enums/TestStatusT.js';
import type { MemUCIS } from '../mem/MemUCIS.js';
import { ByteReader, hasMagic, unsupportedVersion } from './byteReader.js';
import { MEMBER_HISTORY } from './constants.js';

interface HistoryRecord {
  kind?: string | number;
  test_name?: string | null;
  logical_name?: string | null;
  /* flat fields (Python/C compatible) */
  user_name?: string | null;
  seed?: string | null;
  tool_category?: string | null;
  comment?: string | null;
  test_status?: number | null;
  /* Python writes a number of seconds unless the date was set; only text is kept */
  date?: unknown;
  run_cwd?: string | null;
  cmd?: string | null;
  compulsory?: unknown;
  /* nested test_data (TS internal format) */
  test_data?: Record<string, unknown> | null;
}

const MAGIC = 'NHIS';

/** The order of the strings in a binary record. */
const BINARY_STRINGS = [
  'logical_name', 'physical_name', 'user_name', 'seed', 'tool_category',
  'comment', 'date', 'run_cwd', 'cmd', 'args', 'time_unit',
  'vendor_id', 'vendor_tool', 'vendor_tool_version', 'same_tests',
] as const;

/** `test_status` as files number it. These are not the numbers of `TestStatusT`. */
const FILE_TEST_STATUS = new Map<unknown, TestStatusT>([
  [1, TestStatusT.OK],
  [2, TestStatusT.WARNING],
  [3, TestStatusT.ERROR],
  [4, TestStatusT.FATAL],
  [5, TestStatusT.MISSING],
  [6, TestStatusT.MERGE_ERROR],
]);

export class HistoryReader {
  /** Takes the member's bytes, binary or JSON, or its JSON text. */
  read(data: string | Uint8Array, db: MemUCIS): void {
    for (const record of parseRecords(data)) {
      const node = db.createHistoryNode(parseKind(record.kind), record.logical_name ?? record.test_name ?? '');
      node.testStatus = FILE_TEST_STATUS.get(record.test_status) ?? null;
      const raw = record.test_data;
      /* Read testdata fields: prefer flat (Python/C) format, fall back to nested test_data */
      const text = (flat: unknown, nested: string): string => toString(flat) || toString(raw?.[nested]);
      const hasDetails =
        [record.user_name, record.seed, record.tool_category, record.comment].some((value) => value != null) ||
        [record.date, record.run_cwd, record.cmd].some((value) => toString(value) !== '') ||
        toBoolean(record.compulsory);
      if (raw || hasDetails) {
        node.testData = new TestData({
          userName:     text(record.user_name, 'userName'),
          testPlanName: toString(raw?.testPlanName),
          date:         text(record.date, 'date'),
          simElapsed:   toString(raw?.simElapsed),
          runCwd:       text(record.run_cwd, 'runCwd'),
          comment:      text(record.comment, 'comment'),
          userName2:    toString(raw?.userName2),
          toolCategory: text(record.tool_category, 'toolCategory'),
          compulsory:   toBoolean(record.compulsory) || Boolean(raw?.compulsory),
          date2:        toString(raw?.date2),
          simCmd:       text(record.cmd, 'simCmd'),
          elaborCmd:    toString(raw?.elaborCmd),
          seed:         text(record.seed, 'seed'),
          goldenLog:    toString(raw?.goldenLog),
          randstate:    toString(raw?.randstate),
          attributes: new Map<string, string>(Object.entries((raw?.attributes ?? {}) as Record<string, string>)),
        });
      }
    }
  }
}

function parseRecords(data: string | Uint8Array): HistoryRecord[] {
  if (typeof data === 'string') {
    return JSON.parse(data) as HistoryRecord[];
  }
  return hasMagic(data, MAGIC) ? parseBinary(data) : (JSON.parse(new TextDecoder().decode(data)) as HistoryRecord[]);
}

function parseBinary(data: Uint8Array): HistoryRecord[] {
  const reader = new ByteReader(data, MEMBER_HISTORY);
  reader.skip(MAGIC.length);
  const version = reader.u8();
  if (version !== 1) {
    throw unsupportedVersion(MEMBER_HISTORY, version);
  }
  const count = reader.varintNumber();
  const records: HistoryRecord[] = [];
  for (let i = 0; i < count; i += 1) {
    const kind = reader.u8();
    reader.varint(); // parent: reserved, always unset
    const testStatus = reader.varintNumber();
    const compulsory = reader.u8();
    reader.skip(3 * 8); // sim_time, cpu_time, cost
    const record: HistoryRecord = { kind, test_status: testStatus, compulsory };
    for (const name of BINARY_STRINGS) {
      const value = reader.string();
      // The binary form cannot tell an empty string from one that was not set.
      if (value !== '') {
        Object.assign(record, { [name]: value });
      }
    }
    records.push(record);
  }
  return records;
}

function parseKind(value: string | number | undefined): HistoryNodeKind {
  if (value === 'MERGE' || value === HistoryNodeKind.MERGE) {
    return HistoryNodeKind.MERGE;
  }
  if (value === 'NONE' || value === HistoryNodeKind.NONE) {
    return HistoryNodeKind.NONE;
  }
  if (value === 'ALL' || value === HistoryNodeKind.ALL) {
    return HistoryNodeKind.ALL;
  }
  return HistoryNodeKind.TEST;
}

function toString(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

/** Python's API takes "compulsory" as text, and importers also set a number. */
function toBoolean(value: unknown): boolean {
  return value === true || (typeof value === 'number' && value !== 0) ||
    (typeof value === 'string' && !['', '0', 'false'].includes(value.toLowerCase()));
}
