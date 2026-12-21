export type UnifiedDiffLineKind = 'header' | 'hunk' | 'add' | 'del' | 'context'

export interface DiffLine {
  kind: UnifiedDiffLineKind
  text: string
  lineNo: number
}

export type InlineDiffKind = 'same' | 'del' | 'add'

export interface InlineDiffPart {
  text: string
  kind: InlineDiffKind
}

export interface InlineDiffResult {
  beforeParts: InlineDiffPart[]
  afterParts: InlineDiffPart[]
}

const MAX_LCS_TOKENS = 2000

export function parseUnifiedDiff(unifiedDiff: string | null | undefined): DiffLine[] {
  if (!unifiedDiff) {
    return []
  }
  const rawLines = unifiedDiff.replace(/\r\n/g, '\n').split('\n')
  return rawLines.map((text, idx) => {
    let kind: UnifiedDiffLineKind = 'context'
    if (text.startsWith('---') || text.startsWith('+++')) {
      kind = 'header'
    } else if (text.startsWith('@@')) {
      kind = 'hunk'
    } else if (text.startsWith('+')) {
      kind = 'add'
    } else if (text.startsWith('-')) {
      kind = 'del'
    }
    return { kind, text, lineNo: idx + 1 }
  })
}

const TOKEN_RE = /[A-Za-z0-9_]+|\s+|[\u4e00-\u9fff]|[^\sA-Za-z0-9_\u4e00-\u9fff]/g

function tokenize(text: string): string[] {
  return text.match(TOKEN_RE) ?? []
}

function appendPart(list: InlineDiffPart[], kind: InlineDiffKind, text: string): void {
  if (!text) {
    return
  }
  const prev = list[list.length - 1]
  if (prev && prev.kind === kind) {
    prev.text += text
  } else {
    list.push({ kind, text })
  }
}

function prefixSuffixFallback(beforeTokens: string[], afterTokens: string[]): InlineDiffResult {
  let start = 0
  const minLen = Math.min(beforeTokens.length, afterTokens.length)
  while (start < minLen && beforeTokens[start] === afterTokens[start]) {
    start++
  }
  let endB = beforeTokens.length - 1
  let endA = afterTokens.length - 1
  while (endB >= start && endA >= start && beforeTokens[endB] === afterTokens[endA]) {
    endB--
    endA--
  }

  const beforeParts: InlineDiffPart[] = []
  const afterParts: InlineDiffPart[] = []

  const prefix = beforeTokens.slice(0, start).join('')
  appendPart(beforeParts, 'same', prefix)
  appendPart(afterParts, 'same', prefix)

  appendPart(beforeParts, 'del', beforeTokens.slice(start, endB + 1).join(''))
  appendPart(afterParts, 'add', afterTokens.slice(start, endA + 1).join(''))

  const suffix = beforeTokens.slice(endB + 1).join('')
  appendPart(beforeParts, 'same', suffix)
  appendPart(afterParts, 'same', suffix)

  return { beforeParts, afterParts }
}

export function computeInlineDiff(before: string, after: string): InlineDiffResult {
  if (before === after) {
    return {
      beforeParts: before ? [{ kind: 'same', text: before }] : [],
      afterParts: after ? [{ kind: 'same', text: after }] : [],
    }
  }
  const bTokens = tokenize(before)
  const aTokens = tokenize(after)

  if (bTokens.length > MAX_LCS_TOKENS || aTokens.length > MAX_LCS_TOKENS) {
    return prefixSuffixFallback(bTokens, aTokens)
  }

  // Strip common prefix and suffix before running DP LCS to minimize matrix size
  let prefixLen = 0
  const minLen = Math.min(bTokens.length, aTokens.length)
  while (prefixLen < minLen && bTokens[prefixLen] === aTokens[prefixLen]) {
    prefixLen++
  }
  let bEnd = bTokens.length
  let aEnd = aTokens.length
  while (bEnd > prefixLen && aEnd > prefixLen && bTokens[bEnd - 1] === aTokens[aEnd - 1]) {
    bEnd--
    aEnd--
  }

  const bMid = bTokens.slice(prefixLen, bEnd)
  const aMid = aTokens.slice(prefixLen, aEnd)
  const m = bMid.length
  const n = aMid.length

  if (m === 0 || n === 0 || m * n > 400_000) {
    return prefixSuffixFallback(bTokens, aTokens)
  }

  const cols = n + 1
  const dp = new Int32Array((m + 1) * cols)
  for (let i = m - 1; i >= 0; i--) {
    const rowOff = i * cols
    const nextRowOff = (i + 1) * cols
    for (let j = n - 1; j >= 0; j--) {
      if (bMid[i] === aMid[j]) {
        dp[rowOff + j] = dp[nextRowOff + j + 1] + 1
      } else {
        const down = dp[nextRowOff + j]
        const right = dp[rowOff + j + 1]
        dp[rowOff + j] = down >= right ? down : right
      }
    }
  }

  const beforeParts: InlineDiffPart[] = []
  const afterParts: InlineDiffPart[] = []

  const prefixText = bTokens.slice(0, prefixLen).join('')
  appendPart(beforeParts, 'same', prefixText)
  appendPart(afterParts, 'same', prefixText)

  let i = 0
  let j = 0
  while (i < m && j < n) {
    if (bMid[i] === aMid[j]) {
      appendPart(beforeParts, 'same', bMid[i])
      appendPart(afterParts, 'same', aMid[j])
      i++
      j++
    } else if (dp[(i + 1) * cols + j] >= dp[i * cols + (j + 1)]) {
      appendPart(beforeParts, 'del', bMid[i])
      i++
    } else {
      appendPart(afterParts, 'add', aMid[j])
      j++
    }
  }
  while (i < m) {
    appendPart(beforeParts, 'del', bMid[i++])
  }
  while (j < n) {
    appendPart(afterParts, 'add', aMid[j++])
  }

  const suffixText = bTokens.slice(bEnd).join('')
  appendPart(beforeParts, 'same', suffixText)
  appendPart(afterParts, 'same', suffixText)

  return { beforeParts, afterParts }
}
