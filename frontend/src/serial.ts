// 0.74: runs async steps one after another. Each step starts only when the one before it settled (a failure
// does not stop the next), so a step that reads the latest state (e.g. the AI provider list the server sent last)
// never works on a copy an earlier, still running step is about to replace. Pure, scripts/test-serial.mjs.
export type Serial = <T>(step: () => Promise<T>) => Promise<T>;

export function createSerial(): Serial {
  let tail: Promise<unknown> = Promise.resolve();
  return <T>(step: () => Promise<T>) => {
    const next = tail.then(step);
    tail = next.catch(() => undefined);
    return next;
  };
}
