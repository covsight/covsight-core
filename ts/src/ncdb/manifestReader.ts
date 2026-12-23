import { ByteReader, hasMagic, unsupportedVersion } from './byteReader.js';
import { MEMBER_MANIFEST } from './constants.js';

const MAGIC = 'NMAN';

/** What `manifest.json` says about the file. A field the file does not have is '' or 0. */
export interface NcdbManifest {
  format: string;
  version: string;
  ucisVersion: string;
  created: string;
  pathSeparator: string;
  schemaHash: string;
  generator: string;
  historyFormat: string;
  vendorId: string;
  vendorTool: string;
  vendorToolVersion: string;
  ucisStandard: string;
  scopeCount: number;
  coverItemCount: number;
  testCount: number;
  totalHits: bigint;
  coveredBins: number;
}

/** Reads `manifest.json`: binary versions 1 and 2 (the member keeps its old name), and the JSON of older files. */
export class ManifestReader {
  read(buf: Uint8Array): NcdbManifest {
    return hasMagic(buf, MAGIC) ? this.readBinary(buf) : this.readJson(buf);
  }

  private readBinary(buf: Uint8Array): NcdbManifest {
    const reader = new ByteReader(buf, MEMBER_MANIFEST);
    reader.skip(MAGIC.length);
    const version = reader.u8();
    if (version !== 1 && version !== 2) {
      throw unsupportedVersion('NCDB manifest', version);
    }
    // Properties are evaluated in the order of the bytes. Version 2 adds
    // schema and feature numbers after these; nothing here depends on them.
    return {
      format: reader.string(),
      version: reader.string(),
      ucisVersion: reader.string(),
      created: reader.string(),
      pathSeparator: reader.string(),
      schemaHash: reader.string(),
      generator: reader.string(),
      historyFormat: reader.string(),
      vendorId: reader.string(),
      vendorTool: reader.string(),
      vendorToolVersion: reader.string(),
      ucisStandard: reader.string(),
      scopeCount: reader.varintNumber(),
      coverItemCount: reader.varintNumber(),
      testCount: reader.varintNumber(),
      totalHits: reader.varint(),
      coveredBins: reader.varintNumber(),
    };
  }

  private readJson(buf: Uint8Array): NcdbManifest {
    const raw = JSON.parse(new TextDecoder().decode(buf)) as Record<string, unknown>;
    const text = (key: string): string => {
      const value = raw[key];
      return typeof value === 'string' ? value : '';
    };
    const number = (key: string): number => {
      const value = raw[key];
      return typeof value === 'number' ? value : 0;
    };
    return {
      format: text('format'),
      version: text('version'),
      ucisVersion: text('ucis_version'),
      created: text('created'),
      pathSeparator: text('path_separator'),
      schemaHash: text('schema_hash'),
      generator: text('generator'),
      historyFormat: text('history_format'),
      vendorId: text('vendor_id'),
      vendorTool: text('vendor_tool'),
      vendorToolVersion: text('vendor_tool_version'),
      ucisStandard: text('ucis_standard'),
      scopeCount: number('scope_count'),
      coverItemCount: number('coveritem_count'),
      testCount: number('test_count'),
      totalHits: BigInt(Math.trunc(number('total_hits'))),
      coveredBins: number('covered_bins'),
    };
  }
}
