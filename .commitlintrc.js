// Commitlint config — enforces Conventional Commits 1.0.0 + this repository's
// scope allowlist. Reference: https://commitlint.js.org/
//
// Used by the local commit-msg hook (.githooks/commit-msg) and by
// .github/workflows/commitlint.yml, which lints PR titles and commits.
//
// The scope vocabulary is NOT written here. It lives in commit-scopes.json, the
// single machine-readable source, so that no scope name is ever spelled twice in
// two grammars. Do not add scope names to this file. The
// "Verify commitlint admits the same scope set as commit-scopes.json" step in
// commitlint.yml asks commitlint for its effective rule and fails the job unless
// it admits exactly the two tiers of commit-scopes.json.
//
// `ignores` below is empty: no message is skipped before the rules run, so a
// subject that says Merge or Revert is held to the Conventional Commit grammar.
//
// There used to be a second predicate matching dependabot's sign-off line
// anywhere in the message, to route around `body-max-line-length` (dependabot
// bodies routinely carry long compare-URL lines). That was a substring match
// with no authentication of the author: typing the sign-off line into any
// commit, by any author, disabled every rule at once, including
// breaking-change-marker-consistency below. Removed. `body-max-line-length`
// is disabled directly, below, which fixes the one rule that motivated the
// exemption without giving anyone a blanket pass on the rest.
//
// This is JS rather than YAML because `ignores` requires predicate functions.

const SCOPES = require("./commit-scopes.json");

// CLAUDE.md requires BOTH `!` after type/scope AND a `BREAKING CHANGE:` footer
// for a breaking change -- a tightening of the portfolio convention, which
// accepts either on its own. @commitlint/config-conventional has no rule for
// that biconditional, so it is a local plugin rule below. Matches only the
// header's type/scope prefix (up to the first colon), so a `!` appearing
// later, in the subject text, cannot cause a false match.
const BREAKING_MARKER_PATTERN = /^[^:]*!:/;

// A real footer trailer, not just the words appearing somewhere in the
// message. Kept as its own pattern, applied to `parsed.footer` only -- see the
// comment on breakingChangeMarkerConsistency below for why.
const BREAKING_FOOTER_PATTERN = /(^|\n)BREAKING[- ]CHANGE:/;

// Deliberately reads `parsed.footer`, NOT `parsed.notes`: the
// conventional-changelog-conventionalcommits parser (this config's
// parserPreset, via @commitlint/config-conventional) synthesises a
// "BREAKING CHANGE" note from the `!` marker alone -- using the subject as
// its text -- even when no footer was written. Verified against this exact
// parser: `fix!: x` alone parses to
// `notes: [{ title: "BREAKING CHANGE", text: "x" }]` with `footer: null`.
// Keying off `notes` would make the marker-only case look like "both
// present" and always pass, which is the defect this rule exists to close.
// `parsed.footer` is populated only from an actual footer-section trailer,
// so the marker-only and footer-only cases stay distinguishable.
function breakingChangeMarkerConsistency(parsed) {
  const hasMarker = BREAKING_MARKER_PATTERN.test(parsed.header || "");
  const hasFooter = BREAKING_FOOTER_PATTERN.test(parsed.footer || "");

  if (hasMarker && !hasFooter) {
    return [
      false,
      "a `!` breaking-change marker requires a `BREAKING CHANGE:` (or `BREAKING-CHANGE:`) footer",
    ];
  }

  if (hasFooter && !hasMarker) {
    return [
      false,
      "a `BREAKING CHANGE:` footer requires a `!` after the type/scope in the header",
    ];
  }

  return [true];
}

module.exports = {
  extends: ["@commitlint/config-conventional"],

  // commitlint defaults this to true, which layers commitlint's OWN built-in
  // ignore patterns on top of the `ignores` predicate below -- and those
  // built-ins match "Merge branch" / "Merge pull request" / etc. ANYWHERE in
  // the message, not only where it starts. A message with an unrelated
  // header (e.g. `fix!: x` with no footer, which `ignores` below would never
  // exempt) can carry a `Merge branch 'x'` line anywhere in its body and
  // have every rule silently skipped as a result, including
  // breaking-change-marker-consistency. Set to false so the message-shape
  // predicate below is the only thing that decides an exemption.
  defaultIgnores: false,

  // Nothing is skipped. A merge subject is not a Conventional Commit either, so
  // `Merge ...` fails the grammar like any other free-form subject, and a
  // one-parent commit that merely says "Merge" cannot slip through unlinted. A
  // revert is not skipped: git's own subject (`Revert "..."`) fails the grammar,
  // so every revert is written in the one form the release tooling reads,
  // `revert: <the reverted header>` with `This reverts commit <full hash>.` in
  // the body, and is linted as the Conventional Commit it is. The commit-msg hook
  // still skips a TRUE merge commit (git writes its message), by MERGE_HEAD.
  ignores: [],

  plugins: [
    {
      rules: {
        "breaking-change-marker-consistency": (parsed) =>
          breakingChangeMarkerConsistency(parsed),
      },
    },
  ],

  rules: {
    "breaking-change-marker-consistency": [2, "always"],

    // Disabled rather than left at the inherited default (error, 100 chars).
    // This is the rule the removed dependabot `ignores` predicate existed to
    // dodge: dependabot's generated bodies routinely carry long compare-URL
    // lines. Disabling it directly means a genuine dependabot body passes on
    // its own merit -- and so does every other message's body, since line
    // length in a commit body is a formatting preference, not something
    // this repository's other rules (type/scope enum, header length, the
    // breaking-change biconditional) depend on.
    "body-max-line-length": [0],

    "type-enum": [
      2,
      "always",
      [
        "feat",
        "fix",
        "perf",
        "docs",
        "style",
        "refactor",
        "test",
        "build",
        "ci",
        "chore",
        "revert",
      ],
    ],

    "scope-enum": [2, "always", [...SCOPES.canonical, ...SCOPES.deprecated]],

    // warning only — some commits (e.g. a plain `chore:`) may omit the scope
    "scope-empty": [1, "never"],

    "header-max-length": [2, "always", 100],

    "subject-full-stop": [2, "never", "."],

    "body-leading-blank": [2, "always"],

    "footer-leading-blank": [2, "always"],

    "type-empty": [2, "never"],

    "subject-empty": [2, "never"],
  },
};
