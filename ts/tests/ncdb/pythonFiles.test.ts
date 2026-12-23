import { readFileSync } from 'node:fs';
import JSZip from 'jszip';
import { CoverFlagsT, CoverTypeT, EXCLUDED, HistoryNodeKind, ScopeTypeT, TestStatusT } from '../../src/api/index.js';
import { MemUCIS } from '../../src/mem/MemUCIS.js';
import {
  CoverItemFlagsReader,
  CoverItemTypesReader,
  HistoryReader,
  ManifestReader,
  mergeCounts,
  MergeOpsReader,
  NcdbReader,
  NcdbWriter,
  RunsReader,
  ScopeTreeReader,
  SourcesReader,
  StringTable,
  writeVarint,
} from '../../src/ncdb/index.js';

/** Bytes from numbers (as varints), text (length and UTF-8) and raw bytes. */
function bytes(...parts: (number | string | Uint8Array)[]): Uint8Array {
  return Uint8Array.from(
    parts.flatMap((part) => {
      if (typeof part === 'number') {
        return Array.from(writeVarint(BigInt(part)));
      }
      if (typeof part === 'string') {
        const text = new TextEncoder().encode(part);
        return [...writeVarint(BigInt(text.length)), ...text];
      }
      return Array.from(part);
    }),
  );
}

const ascii = (text: string): Uint8Array => new TextEncoder().encode(text);

const MANIFEST_STRINGS = [
  'NCDB', '2.0', '1.0', '2026-12-23T00:00:00Z', '/', 'sha256:0', 'covsight', 'v1', 'vendor', 'tool', '1.2', '2012',
];

function manifest(version: number): Uint8Array {
  const v2 = version === 2 ? [new Uint8Array(16), 2, 0] : [];
  return bytes(ascii('NMAN'), Uint8Array.of(version), ...MANIFEST_STRINGS, 5, 300, 2, 9000, 7, ...v2);
}

/** A file from the TypeScript writer, with some members replaced or added. */
async function fileWith(db: MemUCIS, members: Record<string, Uint8Array>): Promise<Uint8Array> {
  const zip = await JSZip.loadAsync(await new NcdbWriter().toBytes(db));
  for (const [name, data] of Object.entries(members)) {
    zip.file(name, data);
  }
  return zip.generateAsync({ type: 'uint8array' });
}

describe('manifest', () => {
  test.each([1, 2])('reads binary version %i', (version) => {
    expect(new ManifestReader().read(manifest(version))).toMatchObject({
      format: 'NCDB', historyFormat: 'v1', ucisStandard: '2012',
      scopeCount: 5, coverItemCount: 300, testCount: 2, totalHits: 9000n, coveredBins: 7,
    });
  });

  test.each([1, 2])('opens a file with binary version %i', async (version) => {
    const db = await new NcdbReader().readFromBytes(await fileWith(new MemUCIS(), { 'manifest.json': manifest(version) }));
    expect(db.numHistoryNodes()).toBe(0);
  });

  test('names an unknown version and says what to do', async () => {
    const data = await fileWith(new MemUCIS(), { 'manifest.json': manifest(3) });
    await expect(new NcdbReader().readFromBytes(data)).rejects.toThrow(/manifest version 3: a newer @covsight\/core is needed/);
  });

  test('rejects a truncated manifest', () => {
    expect(() => new ManifestReader().read(manifest(2).subarray(0, 12))).toThrow('manifest.json is truncated');
  });

  test('opens an old file with a JSON manifest', async () => {
    // Written by a covsight from before the binary manifest.
    const data = readFileSync(new URL('../../../tests/compat/golden/py_full.cdb', import.meta.url));
    expect((await (await JSZip.loadAsync(data)).file('manifest.json')!.async('string')).startsWith('{')).toBe(true);
    const db = await new NcdbReader().readFromBytes(data);
    expect(Array.from(db.scopes()).length).toBeGreaterThan(0);
  });
});

describe('bin details', () => {
  const { CVGBIN, IGNOREBIN, ILLEGALBIN, TOGGLEBIN } = CoverTypeT;
  const names = ['', 'cp', 'a', 'b', 'c', 'tgl', 'inner', 'd'];
  const strings = new StringTable();
  names.forEach((name) => strings.intern(name));
  const ref = (name: string): number => strings.intern(name);
  // cp holds bins a, b, c (0-2); its children are a toggle pair (3-4) and a coverpoint with bin d (5).
  const tree = bytes(
    0, Number(ScopeTypeT.COVERPOINT), ref('cp'), 0, 2, 3, CVGBIN, ref('a'), ref('b'), ref('c'),
    1, ref('tgl'),
    0, Number(ScopeTypeT.COVERPOINT), ref('inner'), 0, 0, 1, CVGBIN, ref('d'),
  );

  function read(types: Uint8Array, flags: Uint8Array): unknown[] {
    const db = new MemUCIS();
    new ScopeTreeReader(strings, [], {
      types: new CoverItemTypesReader().read(types),
      flags: new CoverItemFlagsReader().read(flags),
    }).read(tree, db, [1n, 2n, 3n, 4n, 5n, 6n][Symbol.iterator]());
    const rows: unknown[] = [];
    const walk = (scope: Pick<MemUCIS, 'coverItems' | 'scopes'>): void => {
      for (const item of scope.coverItems()) {
        rows.push([item.name, item.coverType, item.data.count, item.data.atLeast, item.data.goal, item.flags, item.isExcluded()]);
      }
      for (const child of scope.scopes()) {
        walk(child);
      }
    };
    walk(db);
    return rows;
  }

  test('gives each bin its own type, "at least", goal and flags', () => {
    // b is an ignore bin, c illegal, d has a goal; runs count from the end of the one before.
    const types = bytes(1, 3, 1, 1, IGNOREBIN, 0, 0, 0, 1, ILLEGALBIN, 4, 0, 2, 1, CVGBIN, 2, 100);
    const flags = bytes(1, 3, 0, CoverFlagsT.EXCLUDE_FILE, 4, CoverFlagsT.EXCLUDE_PRAGMA, 1, 0xf0000019);
    expect(read(types, flags)).toEqual([
      ['a', CVGBIN, 1n, 1n, 0n, 0x40, true],
      ['b', IGNOREBIN, 2n, 0n, 0n, 0x01, false],
      ['c', ILLEGALBIN, 3n, 4n, 0n, 0x01, false],
      ['0 -> 1', TOGGLEBIN, 4n, 0n, 0n, 0x01, false],
      ['1 -> 0', TOGGLEBIN, 5n, 0n, 0n, 0x20, true],
      ['d', CVGBIN, 6n, 2n, 100n, 0xf0000019, false],
    ]);
  });

  test('uses the values of the scope and type when the members are missing', () => {
    expect(read(new Uint8Array(), new Uint8Array())[1]).toEqual(['b', CVGBIN, 2n, 1n, 0n, 0x19, false]);
  });

  test('refuses versions it does not know, rather than showing excluded bins as gaps', () => {
    expect(() => new CoverItemFlagsReader().read(bytes(2, 0))).toThrow(/coveritem_flags.bin version 2: a newer/);
    expect(() => new CoverItemTypesReader().read(bytes(2, 0))).toThrow(/coveritem_types.bin version 2: a newer/);
  });

  test('EXCLUDED is the four exclusion flags', () => {
    expect(EXCLUDED).toBe(0x1e0);
  });
});

describe('history and sources', () => {
  test('reads each test status by its number in the file', () => {
    const db = new MemUCIS();
    const records = [1, 2, 3, 4, 5, 6, 0, 99, undefined].map((status) => ({ kind: 'TEST', logical_name: 't', test_status: status }));
    new HistoryReader().read(JSON.stringify(records), db);
    expect(records.map((_, i) => db.historyNode(i).testStatus)).toEqual([
      TestStatusT.OK, TestStatusT.WARNING, TestStatusT.ERROR, TestStatusT.FATAL, TestStatusT.MISSING, TestStatusT.MERGE_ERROR,
      null, null, null,
    ]);
  });

  test('keeps the command, folder, date and "compulsory" of a test', () => {
    const db = new MemUCIS();
    new HistoryReader().read(JSON.stringify([
      { logical_name: 't', cmd: 'run', run_cwd: '/sim', date: '20261223', compulsory: '1' },
      { logical_name: 'u', date: 1766500000, compulsory: '0' },
    ]), db);
    expect(db.historyNode(0).testData).toMatchObject({ simCmd: 'run', runCwd: '/sim', date: '20261223', compulsory: true });
    expect(db.historyNode(1).testData).toBeNull();
  });

  test('reads the binary history', () => {
    const db = new MemUCIS();
    const numbers = new Uint8Array(24);
    new HistoryReader().read(bytes(
      ascii('NHIS'), 1, 2,
      1, 0, 4, 1, numbers, 't_fail', '', 'me', '42', 'sim', '', '', '/sim', 'run', '', '', '', '', '', '',
      2, 0, 1, 0, numbers, 'all', ...Array<string>(14).fill(''),
    ), db);
    expect(db.historyNode(0)).toMatchObject({
      kind: HistoryNodeKind.TEST, testName: 't_fail', testStatus: TestStatusT.FATAL,
      testData: { userName: 'me', seed: '42', toolCategory: 'sim', runCwd: '/sim', simCmd: 'run', compulsory: true },
    });
    expect(db.historyNode(1)).toMatchObject({
      kind: HistoryNodeKind.MERGE, testName: 'all', testStatus: TestStatusT.OK, testData: null,
    });
    expect(() => new HistoryReader().read(bytes(ascii('NHIS'), 2), db)).toThrow(/history.json version 2/);
  });

  test('reads the binary sources', () => {
    const db = new MemUCIS();
    const data = bytes(ascii('NSRC'), 1, 2, 'a.sv', 'b.sv');
    const handles = new SourcesReader().readToArray(data, db);
    expect(handles).toEqual(new SourcesReader().readToArray('["a.sv","b.sv"]', db));
    expect(handles).toHaveLength(2);
    expect(() => new SourcesReader().readToArray(bytes(ascii('NSRC'), 2), db)).toThrow(/sources.json version 2/);
  });
});

describe('several runs in one file', () => {
  const counts = (...values: number[]): Uint8Array => bytes(Uint8Array.of(1), values.length, ...values);
  const runs = (members: string[], version = 1): Uint8Array =>
    ascii(JSON.stringify({ version, runs: members.map((member, i) => ({ run_id: `r${i}`, member })) }));

  async function read(members: Record<string, Uint8Array>): Promise<bigint[]> {
    const db = new MemUCIS();
    const cp = db.createScope('top').createCovergroupDef('cg').createCoverpoint('cp');
    for (const [name, count] of [['a', 1n], ['b', 0n], ['c', 5n]] as const) {
      cp.createBin(name, CoverTypeT.CVGBIN, count, 1n);
    }
    const result = await new NcdbReader().readFromBytes(await fileWith(db, members));
    let scope: Pick<MemUCIS, 'coverItems' | 'scopes'> = result;
    for (let depth = 0; depth < 3; depth += 1) {
      scope = Array.from(scope.scopes())[0];
    }
    return Array.from(scope.coverItems(), (item) => item.data.count);
  }

  const two = {
    'runs.json': runs(['counts.bin', 'counts/run-00000.bin']),
    'counts/run-00000.bin': counts(2, 3, 4),
  };

  test('adds up the counts', async () => {
    expect(await read({})).toEqual([1n, 0n, 5n]);
    expect(await read(two)).toEqual([3n, 3n, 9n]);
  });

  test('takes the maximum for the bins that ask for it', async () => {
    expect(await read({ ...two, 'merge_ops.bin': bytes(1, 2, 0, 1, 2, 1) })).toEqual([2n, 3n, 5n]);
  });

  test('uses only the listed runs, and the plain counts when none is listed', async () => {
    expect(await read({ ...two, 'runs.json': runs(['counts/run-00000.bin']) })).toEqual([2n, 3n, 4n]);
    expect(await read({ ...two, 'runs.json': runs([]) })).toEqual([1n, 0n, 5n]);
  });

  test('leaves out a listed run that has no counts', async () => {
    expect(await read({ 'runs.json': runs(['counts.bin', 'counts/run-00007.bin']) })).toEqual([1n, 0n, 5n]);
  });

  test('combines runs of different length', () => {
    expect(mergeCounts([[1n], [2n, 3n, 4n], [5n, 6n]], new Map([[1, 1]]))).toEqual([8n, 6n, 4n]);
    expect(mergeCounts([])).toEqual([]);
  });

  test('refuses versions and operations it does not know, rather than showing wrong counts', async () => {
    await expect(read({ ...two, 'runs.json': runs([], 2) })).rejects.toThrow(/runs.json version 2: a newer/);
    await expect(read({ ...two, 'merge_ops.bin': bytes(2, 0) })).rejects.toThrow(/merge_ops.bin version 2: a newer/);
    expect(() => new MergeOpsReader().read(bytes(1, 1, 0, 9))).toThrow(/Unknown operation 9 in merge_ops.bin/);
    expect(new RunsReader().read(new Uint8Array())).toEqual([]);
  });
});
