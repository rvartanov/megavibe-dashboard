// Finds what `node --check` does not: names that do not exist, and leftovers of a merge. The
// vendored design system is checked in its own repository.
import globals from "globals";

export default [
  { ignores: ["**/ds/**"] },
  {
    files: ["**/*.js"],
    languageOptions: {
      ecmaVersion: 2024,
      sourceType: "module",
      globals: { ...globals.browser, ...globals.serviceworker, ...globals.audioWorklet },
    },
    rules: {
      "no-undef": "error",
      "no-unused-vars": "error",
      "no-redeclare": "error",
      "no-dupe-keys": "error",
      "no-unreachable": "error",
    },
  },
];
