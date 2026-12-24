// Compiles Mailspring's stylesheets with a theme the way Mailspring does,
// through its less-cache with the import paths from compile-cache-less.ts.
// Each one is compiled twice: with the theme, and with the theme flattened
// the way Mailspring's own themes are written. Both must compile, and come
// out the same.
//
// node check.js <less-cache> <Mailspring's app folder> <theme> <flat theme> <cache folder>
const fs = require('fs');
const path = require('path');
const [lessCache, app, theme, flat, cacheDir] = process.argv.slice(2);
const LessCache = require(lessCache);

const compiler = (themeDir, name) =>
  new LessCache({
    cacheDir: path.join(cacheDir, name),
    resourcePath: app,
    importPaths: [
      path.join(themeDir, 'styles'),
      path.join(app, 'internal_packages', 'ui-light', 'styles'),
      path.join(app, 'static', 'style'),
      path.join(app, 'static', 'style', 'base'),
    ],
  });
const withTheme = compiler(theme, 'theme');
const withFlat = compiler(flat, 'flat');

// A package loads its index stylesheet, or every one if it has none
// (package.ts). The other themes are skipped: only the one in use is loaded.
const packageSheets = (dir) => {
  const names = fs.readdirSync(dir).filter((name) => name.endsWith('.less'));
  const index = names.find((name) => name.startsWith('index.'));
  return (index ? [index] : names).map((name) => path.join(dir, name));
};
const internal = path.join(app, 'internal_packages');
const sheets = [
  // Mailspring's own, which ThemeManager loads by name
  path.join(app, 'static', 'style', 'index.less'),
  path.join(app, 'static', 'style', 'email-frame.less'),
  ...fs
    .readdirSync(internal)
    .filter((name) => !name.startsWith('ui-'))
    .map((name) => path.join(internal, name, 'styles'))
    .filter((dir) => fs.existsSync(dir))
    .flatMap(packageSheets),
];

let failed = false;
const compile = (cache, sheet) => {
  try {
    return cache.readFileSync(sheet);
  } catch (error) {
    console.log(`doesn't compile: ${sheet}\n  ${error.message}`);
    failed = true;
    return null;
  }
};
const check = (sheet, flatSheet = sheet) => {
  const css = compile(withTheme, sheet);
  if (css == null) return;
  const flatCss = compile(withFlat, flatSheet);
  if (flatCss == null || css === flatCss) return;
  const lines = css.split('\n');
  const flatLines = flatCss.split('\n');
  const at = lines.findIndex((line, i) => line !== flatLines[i]);
  console.log(`comes out differently than with the theme flattened: ${sheet}`);
  console.log(`  line ${at + 1}: ${lines[at]}\n  flattened: ${flatLines[at]}`);
  failed = true;
};

const themeSheets = packageSheets(path.join(theme, 'styles'));
themeSheets.forEach((sheet) => check(sheet, path.join(flat, 'styles', path.basename(sheet))));
sheets.forEach((sheet) => check(sheet));

console.log(`checked ${themeSheets.length + sheets.length} stylesheets`);
process.exit(failed ? 1 : 0);
