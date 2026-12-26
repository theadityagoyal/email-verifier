const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const { parse } = require('@babel/parser')
const traverse = require('@babel/traverse').default
const postcss = require('postcss')
const tailwind = require('tailwindcss')

const files = fs.readdirSync('src', { recursive: true }).filter(f => /\.jsx?$/.test(f))
const read = file => fs.readFileSync('src/' + file, 'utf8')

test('app actions use in-app dialogs instead of browser popups', () => {
  for (const file of files) {
    assert.doesNotMatch(read(file), /\b(?:alert|confirm|prompt)\s*\(/, file)
  }
})

test('JavaScript and JSX references resolve', () => {
  const browser = new Set(['window', 'location', 'document', 'navigator', 'localStorage',
    'sessionStorage', 'FileReader', 'requestAnimationFrame', 'cancelAnimationFrame',
    'getComputedStyle', 'ResizeObserver', 'IntersectionObserver', 'CustomEvent',
    'alert', 'confirm', 'File', 'fetch', 'FormData', 'Blob', 'AbortSignal'])
  for (const file of files) {
    const ast = parse(read(file), { sourceType: 'module', plugins: ['jsx'] })
    traverse(ast, {
      Program(path) {
        const missing = Object.keys(path.scope.globals)
          .filter(name => !(name in globalThis) && !browser.has(name))
        assert.deepEqual(missing, [], file + ' missing ' + missing.join(', '))
      },
    })
  }
})

test('theme colors and spinners have generated CSS', async () => {
  const { default: config } = await import('../tailwind.config.js')
  const { root } = await postcss([tailwind(config)]).process('@tailwind utilities;', { from: undefined })
  const selectors = new Set()
  root.walkRules(rule => {
    const selector = rule.selector.replaceAll('\\2c ', ',').replaceAll('\\', '')
    for (const match of selector.matchAll(/(?:bg|text|ring|border|from|to)-\[color:color-mix\([^\]]+\)\]/g)) {
      selectors.add(match[0])
    }
    if (selector === '.border-[3px]') selectors.add('spinner')
  })
  assert.ok(selectors.has('spinner'))
  for (const file of files) {
    const source = read(file)
    assert.doesNotMatch(source, /(?:text|bg|border|ring)-\[var\(--[\w-]+\)\]\//, file)
    for (const [utility] of source.matchAll(/(?:bg|text|ring|border|from|to)-\[color:color-mix\([^\]]+\)\]/g)) {
      assert.ok(selectors.has(utility), file + ' ' + utility)
    }
  }
})
