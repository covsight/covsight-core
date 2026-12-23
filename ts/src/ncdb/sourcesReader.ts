import type { FileHandle } from '../api/FileHandle.js';
import type { MemUCIS } from '../mem/MemUCIS.js';
import { ByteReader, hasMagic, unsupportedVersion } from './byteReader.js';
import { MEMBER_SOURCES } from './constants.js';

const MAGIC = 'NSRC';

export class SourcesReader {
  /** Takes the member's bytes, binary or JSON, or its JSON text. */
  readToArray(data: string | Uint8Array, db: MemUCIS): FileHandle[] {
    return this.paths(data).map((filePath) => db.getFileHandle(filePath));
  }

  private paths(data: string | Uint8Array): string[] {
    if (typeof data === 'string') {
      return JSON.parse(data) as string[];
    }
    if (!hasMagic(data, MAGIC)) {
      return JSON.parse(new TextDecoder().decode(data)) as string[];
    }
    const reader = new ByteReader(data, MEMBER_SOURCES);
    reader.skip(MAGIC.length);
    const version = reader.u8();
    if (version !== 1) {
      throw unsupportedVersion(MEMBER_SOURCES, version);
    }
    const count = reader.varintNumber();
    const paths: string[] = [];
    for (let i = 0; i < count; i += 1) {
      paths.push(reader.string());
    }
    return paths;
  }
}
