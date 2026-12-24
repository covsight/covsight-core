export type WaiverKind = 'waived' | 'infeasible';

const KINDS: readonly unknown[] = ['waived', 'infeasible'];

/** Accepts that some bins are not hit. */
export interface Waiver {
  id: string;
  /** Glob over scope paths separated by `/`: `*` is any text within one segment, `**` any number of segments. */
  scopePattern: string;
  /** Glob over bin names; `*` means every bin of the scope. */
  binPattern: string;
  rationale: string;
  approver: string;
  approvedAt: string;
  /** ISO 8601 time in UTC; empty when the waiver does not expire. */
  expiresAt: string;
  /** `active`, `expired` or `revoked`. */
  status: string;
  /** `waived`: the bin could be hit, and that it is not was accepted. `infeasible`: it cannot be hit. */
  kind: WaiverKind;
}

/** The waivers of a database (`waivers.json`), or of a file with the same content. */
export class WaiverSet {
  constructor(public readonly waivers: readonly Waiver[] = []) {}

  /** Throws for a waiver without an id or of an unknown kind, as the Python library does. */
  static fromJson(text: string): WaiverSet {
    const data = JSON.parse(text) as { waivers?: Record<string, unknown>[] } | null;
    if (data === null || typeof data !== 'object' || Array.isArray(data)) {
      throw new Error('Not a waiver file: expected an object with "waivers"');
    }
    return new WaiverSet((data.waivers ?? []).map(parseWaiver));
  }

  static fromBytes(data: Uint8Array): WaiverSet {
    return WaiverSet.fromJson(new TextDecoder().decode(data));
  }

  /** The waivers that apply at `timestamp`, written like `2026-12-24T00:00:00Z`. */
  activeAt(timestamp: string): WaiverSet {
    return new WaiverSet(
      this.waivers.filter((w) => w.status === 'active' && (w.expiresAt === '' || w.expiresAt > timestamp)),
    );
  }
}

function parseWaiver(record: Record<string, unknown>): Waiver {
  const text = (key: string, missing: string): string => {
    const value = record[key];
    if (value === undefined) {
      return missing;
    }
    if (typeof value !== 'string') {
      throw new Error(`Waiver ${JSON.stringify(record.id)}: "${key}" must be text`);
    }
    return value;
  };
  if (record.id === undefined) {
    throw new Error('A waiver has no "id"');
  }
  const kind = [undefined, null, ''].includes(record.kind as null) ? 'waived' : record.kind;
  if (!KINDS.includes(kind)) {
    throw new Error(`Waiver ${JSON.stringify(record.id)}: unknown kind ${JSON.stringify(kind)}; expected one of ${KINDS.join(', ')}`);
  }
  return {
    id: text('id', ''),
    scopePattern: text('scope_pattern', '**'),
    binPattern: text('bin_pattern', '*'),
    rationale: text('rationale', ''),
    approver: text('approver', ''),
    approvedAt: text('approved_at', ''),
    expiresAt: text('expires_at', ''),
    status: text('status', 'active'),
    kind: kind as WaiverKind,
  };
}

/** Turns a waiver's glob into a test of a whole path or bin name. */
export function waiverGlob(pattern: string): (text: string) => boolean {
  const source = pattern.replace(/\*\*\/|\*\*|\*|[\\^$.+?()[\]{}|/]/g, (part) => {
    switch (part) {
      case '**/':
        return '(?:[^\\n]+/)?';
      case '**':
        return '[^\\n]*';
      case '*':
        return '[^/]*';
      default:
        return `\\${part}`;
    }
  });
  const regex = new RegExp(`^(?:${source})$`, 'u');
  return (text) => regex.test(text);
}
