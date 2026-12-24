/**
 * Questions of which only the newest counts: a slow answer to an earlier one (another volume, another page, a
 * request that failed meanwhile) must not land on what the user looks at now. `ask()` starts a question and returns
 * whether it is still the newest one; `forget()` lets no answer in any more. Tests: scripts/test-latest.mjs
 */
export interface Latest {
  ask: () => () => boolean;
  forget: () => void;
}

export function createLatest(): Latest {
  let newest = 0;
  return {
    ask: () => {
      const mine = ++newest;
      return () => mine === newest;
    },
    forget: () => {
      newest++;
    },
  };
}
