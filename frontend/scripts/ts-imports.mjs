// lets a test run a src/ module that imports another one ("./placeKeeper", as Vite reads it): the missing ".ts" is
// added. Import it before the module: import "./ts-imports.mjs"; const m = await import("../src/audioLocal.ts");
import { registerHooks } from "node:module";

registerHooks({
  resolve: (name, context, next) => next(/^\.\.?\/[^.]*$/.test(name) ? `${name}.ts` : name, context),
});
