import { readVarint } from './varint.js';

/** Steps through the bytes of one archive member; throws when they run out. Internal: not exported from the package. */
export class ByteReader {
  private offset = 0;
  private readonly view: DataView;

  constructor(
    private readonly buf: Uint8Array,
    /** Archive member name, for error messages. */
    private readonly member: string,
  ) {
    this.view = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  }

  skip(length: number): void {
    this.take(length);
  }

  u8(): number {
    return this.view.getUint8(this.take(1));
  }

  u32(): number {
    return this.view.getUint32(this.take(4), true);
  }

  f32(): number {
    return this.view.getFloat32(this.take(4), true);
  }

  f64(): number {
    return this.view.getFloat64(this.take(8), true);
  }

  bytes(length: number): Uint8Array {
    const start = this.take(length);
    return this.buf.subarray(start, start + length);
  }

  /** Everything not read yet. */
  rest(): Uint8Array {
    return this.bytes(this.buf.length - this.offset);
  }

  varint(): bigint {
    const { value, bytesRead } = readVarint(this.buf, this.offset);
    this.offset += bytesRead;
    return value;
  }

  varintNumber(): number {
    return Number(this.varint());
  }

  /** A varint byte length followed by that many bytes of UTF-8. */
  string(): string {
    const length = this.varintNumber();
    return new TextDecoder().decode(this.bytes(length));
  }

  private take(length: number): number {
    const start = this.offset;
    if (start + length > this.buf.length) {
      throw new Error(`${this.member} is truncated`);
    }
    this.offset = start + length;
    return start;
  }
}

export function hasMagic(buf: Uint8Array, magic: string): boolean {
  return buf.length >= magic.length && Array.from(magic).every((char, i) => buf[i] === char.charCodeAt(0));
}

export function unsupportedVersion(what: string, version: number): Error {
  return new Error(`Unsupported ${what} version ${version}: a newer @covsight/core is needed to read this file`);
}
