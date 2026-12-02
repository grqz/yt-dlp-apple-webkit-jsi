// Builds a drop-in EJS core solver from a yt-dlp/ejs checkout.
// The ejs esbuild config externalises meriyah/astring (emitting require())
// and exports a namespace object, which the yt-dlp runtime contract
// (_construct_stdin: `Object.assign(globalThis, lib); jsc(data)`) cannot use.
// This produces the contract-compliant form: a callable `jsc` that reads
// meriyah/astring from the globals provided by the lib script.
import { createRequire } from 'node:module';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const EJS_SRC = process.env.EJS_SRC;
const OUTFILE = process.argv[2];
if (!EJS_SRC) {
  console.error('EJS_SRC must point at a yt-dlp/ejs checkout with node_modules installed');
  process.exit(2);
}
if (!OUTFILE) {
  console.error('usage: EJS_SRC=/path/to/ejs node build_solver_core.mjs <outfile.min.js>');
  process.exit(2);
}

const require = createRequire(join(EJS_SRC, 'package.json'));
const esbuild = require('esbuild');

const GLOBALS_SHIM = `
const lookup = (name) => {
  const g = globalThis;
  const o =
    g[name] ?? g.lib?.[name] ?? g.lib?.lib?.[name] ?? g.lib?.default?.[name];
  if (!o) throw new Error("EJS: global '" + name + "' is not available");
  return o;
};
export const parse = (...args) => lookup('meriyah').parse(...args);
export const generate = (...args) => lookup('astring').generate(...args);
`;

const dir = mkdtempSync(join(tmpdir(), 'ejs-core-build-'));
const entry = join(dir, 'entry.ts');
writeFileSync(
  entry,
  `import main from ${JSON.stringify(join(EJS_SRC, 'src/yt/solver/main.ts'))};\n` +
    'globalThis.jsc = main;\n',
);

await esbuild.build({
  entryPoints: [entry],
  outfile: OUTFILE,
  bundle: true,
  minify: true,
  format: 'iife',
  target: 'es2020',
  legalComments: 'none',
  banner: {
    js: [
      '/*!',
      ' * SPDX-License-Identifier: Unlicense',
      ' * This file was automatically generated from https://github.com/yt-dlp/ejs',
      ' * (dependencies are read from globalThis.meriyah/astring, i.e. the EJS lib script)',
      ' */',
    ].join('\n'),
  },
  plugins: [
    {
      name: 'ejs-globals',
      setup(build) {
        build.onResolve({ filter: /^(meriyah|astring)$/ }, (args) => ({
          path: args.path,
          namespace: 'ejs-globals',
        }));
        build.onLoad({ filter: /.*/, namespace: 'ejs-globals' }, () => ({
          contents: GLOBALS_SHIM,
          loader: 'js',
        }));
      },
    },
  ],
});

console.log('built', OUTFILE);
