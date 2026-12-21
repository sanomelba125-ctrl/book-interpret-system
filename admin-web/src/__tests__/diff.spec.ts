import { describe, expect, it } from 'vitest'
import { computeInlineDiff, parseUnifiedDiff } from '@/utils/diff'

describe('diff utilities', () => {
  it('parses unified diff headers, hunks, additions, deletions, and context lines', () => {
    const sample = [
      '--- before',
      '+++ after',
      '@@ -1,3 +1,3 @@',
      ' 相同行',
      '-删除旧事实',
      '+补充新事实',
    ].join('\n')

    const lines = parseUnifiedDiff(sample)
    expect(lines).toHaveLength(6)
    expect(lines.map((l) => l.kind)).toEqual(['header', 'header', 'hunk', 'context', 'del', 'add'])
    expect(lines[4].lineNo).toBe(5)
    expect(parseUnifiedDiff('')).toEqual([])
  })

  it('handles identical texts with same spans only', () => {
    const res = computeInlineDiff('分工提升劳动效率。', '分工提升劳动效率。')
    expect(res.beforeParts).toEqual([{ kind: 'same', text: '分工提升劳动效率。' }])
    expect(res.afterParts).toEqual([{ kind: 'same', text: '分工提升劳动效率。' }])
  })

  it('highlights Chinese character edits and English word replacements', () => {
    const zh = computeInlineDiff('亚当斯密于1777年出版国富论。', '亚当斯密于1776年出版国富论。')
    expect(zh.beforeParts.some((p) => p.kind === 'del' && p.text.includes('1777'))).toBe(true)
    expect(zh.afterParts.some((p) => p.kind === 'add' && p.text.includes('1776'))).toBe(true)

    const en = computeInlineDiff('Pin factory makes twenty pins.', 'Pin factory makes ten pins.')
    expect(en.beforeParts.some((p) => p.kind === 'del' && p.text === 'twenty')).toBe(true)
    expect(en.afterParts.some((p) => p.kind === 'add' && p.text === 'ten')).toBe(true)
  })

  it('falls back cleanly to prefix/suffix diff for very long texts', () => {
    const shared = 'word '.repeat(2200)
    const res = computeInlineDiff(`${shared}OLDEND`, `${shared}NEWEND`)
    expect(res.beforeParts.some((p) => p.kind === 'del' && p.text === 'OLDEND')).toBe(true)
    expect(res.afterParts.some((p) => p.kind === 'add' && p.text === 'NEWEND')).toBe(true)
  })
})
