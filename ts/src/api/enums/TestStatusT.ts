/**
 * How a test ended. These numbers are this library's own: a file, and the
 * Python library, number the statuses differently.
 */
export enum TestStatusT {
  OK = 0,
  FAILED,
  ERROR,
  FATAL,
  COMPILE,
  WARNING,
  /** The test's run was not found. */
  MISSING,
  MERGE_ERROR,
}
