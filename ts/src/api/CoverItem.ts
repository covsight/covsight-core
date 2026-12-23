import { CoverData } from './CoverData.js';
import { EXCLUDED } from './enums/CoverFlagsT.js';

export abstract class CoverItem {
  /** `CoverFlagsT` bits, unsigned. */
  flags = 0;

  constructor(
    public readonly coverType: number,
    public readonly name: string,
    public data: CoverData,
  ) {}

  /** True when the bin was excluded from coverage, for any reason. An ignore bin is not excluded: see `coverType`. */
  isExcluded(): boolean {
    return (this.flags & EXCLUDED) !== 0;
  }
}
