import type { TestData } from './TestData.js';
import { HistoryNodeKind } from './enums/HistoryNodeKind.js';
import type { TestStatusT } from './enums/TestStatusT.js';

export abstract class HistoryNode {
  /** How the test ended, or null when the file does not say; null must not be shown as passed. */
  testStatus: TestStatusT | null = null;
  /** Attributes that the file gives the test. */
  readonly attributes = new Map<string, unknown>();

  constructor(
    public readonly kind: HistoryNodeKind,
    public testName: string | null,
    public testData: TestData | null,
    public readonly parent: HistoryNode | null = null,
  ) {}
}
