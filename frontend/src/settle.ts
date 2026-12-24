/**
 * Values that change quickly (a slider being dragged, an arrow key held down): only the one it stops at counts, once
 * no other came for `ms`.
 */
export class Settle<T> {
  private readonly done: (value: T) => void;
  private readonly ms: number;
  private timer: ReturnType<typeof setTimeout> | undefined;
  constructor(done: (value: T) => void, ms: number) {
    this.done = done;
    this.ms = ms;
  }

  at(value: T): void {
    this.drop();
    this.timer = setTimeout(() => this.done(value), this.ms);
  }

  drop(): void {
    clearTimeout(this.timer);
  }
}
