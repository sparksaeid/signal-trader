// Hook dependency arrays only.
//
// This project has no lint step by design -- the gate is tsc, prettier, vitest
// and a build -- and the one class of defect that gate cannot see is a stale
// dependency array. `SignalsScreen` shipped four of them: every value derived
// from the query was pinned to the first render, so a signal arriving while the
// screen was open showed up only after the Mini App was closed and reopened.
// Nothing about that is a type error and nothing about it fails a test.
//
// So: one plugin, two rules, no style opinions.
import reactHooks from 'eslint-plugin-react-hooks'
import tseslint from 'typescript-eslint'

export default tseslint.config({
  files: ['src/**/*.ts', 'src/**/*.tsx'],
  plugins: { 'react-hooks': reactHooks },
  languageOptions: { parser: tseslint.parser, parserOptions: { ecmaFeatures: { jsx: true } } },
  rules: {
    'react-hooks/rules-of-hooks': 'error',
    'react-hooks/exhaustive-deps': 'error',
  },
})
