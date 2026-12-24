import JSZip from 'jszip';
import { HistoryNodeKind } from '../../src/api/index.js';
import { MemUCIS } from '../../src/mem/MemUCIS.js';
import { NcdbReader, NcdbWriter, RunStatsReader, TestAttributesReader, TestHits, WaiverSet } from '../../src/ncdb/index.js';

const ascii = (text: string): Uint8Array => new TextEncoder().encode(text);

/* What these readers return for whole files is compared with Python in tests/compat. */

describe('hits of each test', () => {
  it('names the member that is cut short', () => {
    const hits = new TestHits();
    hits.add(3, Uint8Array.from([2, 5, 1]));
    expect(() => [...hits.hits(3)]).toThrow();
    expect([...hits.hits(4)]).toEqual([]);
  });

  it('knows which members hold hits', () => {
    expect(['contrib/12.bin', 'contrib/x.bin', 'contrib/', 'counts.bin'].map((name) => TestHits.historyIndex(name)))
      .toEqual([12, null, null, null]);
  });
});

describe('waivers', () => {
  it('refuses a waiver it would misread', () => {
    expect(() => WaiverSet.fromJson('{"waivers":[{"id":"W","kind":"maybe"}]}')).toThrow(/"W": unknown kind "maybe"/);
    expect(() => WaiverSet.fromJson('{"waivers":[{"scope_pattern":"cg"}]}')).toThrow(/no "id"/);
    expect(() => WaiverSet.fromJson('{"waivers":[{"id":"W","expires_at":5}]}')).toThrow(/"expires_at" must be text/);
    expect(() => WaiverSet.fromJson('[]')).toThrow(/Not a waiver file/);
  });

  it('leaves out expired and revoked ones', () => {
    const set = WaiverSet.fromJson(JSON.stringify({ waivers: [
      { id: 'always' }, { id: 'later', expires_at: '2026-02-01T00:00:00Z' },
      { id: 'now', expires_at: '2026-01-01T00:00:00Z' }, { id: 'revoked', status: 'revoked' },
    ] }));
    expect(set.activeAt('2026-01-01T00:00:00Z').waivers.map((w) => w.id)).toEqual(['always', 'later']);
  });

  it('opens a file whose waivers are malformed, and says so when they are asked for', async () => {
    const zip = await JSZip.loadAsync(await new NcdbWriter().toBytes(new MemUCIS()));
    zip.file('waivers.json', '{"waivers":[{"id":"W","kind":"maybe"}]}');
    const db = await new NcdbReader().readFromBytes(await zip.generateAsync({ type: 'uint8array' }));
    expect(() => db.getWaivers()).toThrow(/unknown kind/);
    await new NcdbReader().readIntoFromBytes(await new NcdbWriter().toBytes(new MemUCIS()), db);
    expect(db.getWaivers()).toBeNull();
  });
});

describe('test attributes', () => {
  it('reads numbers that JSON does not have, and leaves text alone', () => {
    const db = new MemUCIS();
    db.createHistoryNode(HistoryNodeKind.TEST, 't');
    new TestAttributesReader().read(
      ascii('{"version":2,"scopes":[],"history":[{"idx":0,"kind":"TEST","attrs":{"a":NaN,"b":-Infinity,"c":"NaN \\" NaN"}}]}'), db);
    expect(Object.fromEntries(db.historyNode(0).attributes)).toEqual({ a: null, b: null, c: 'NaN " NaN' });
  });
});

describe('run statistics', () => {
  it('refuses a member that is something else', () => {
    expect(() => new RunStatsReader().read(ascii('something else'), new Uint8Array())).toThrow(/test_registry.bin/);
  });
});
