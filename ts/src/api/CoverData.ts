export class CoverData {
  constructor(
    public count: bigint = 0n,
    public atLeast: bigint = 1n,
    /** The bin's own goal; 0 when none was recorded. */
    public goal: bigint = 0n,
  ) {}

  isCovered(): boolean {
    return this.count >= this.atLeast;
  }
}
