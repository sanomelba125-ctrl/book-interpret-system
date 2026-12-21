export function isSafeHttpsUrl(url: string | null | undefined): boolean {
  if (!url || typeof url !== 'string') {
    return false
  }
  const trimmed = url.trim()
  if (!trimmed) {
    return false
  }
  try {
    const parsed = new URL(trimmed)
    return (
      parsed.protocol === 'https:' &&
      parsed.hostname.length > 0 &&
      !parsed.username &&
      !parsed.password
    )
  } catch {
    return false
  }
}

function copyUrlFallback(trimmed: string): boolean {
  if (typeof uni === 'undefined' || typeof uni.setClipboardData !== 'function') {
    return false
  }
  try {
    uni.setClipboardData({
      data: trimmed,
      success: () => {
        if (typeof uni.showToast === 'function') {
          uni.showToast({ title: '已复制核验链接', icon: 'none' })
        }
      },
    })
    return true
  } catch {
    return false
  }
}

export function openExternalHttpsUrl(url: string): boolean {
  if (!isSafeHttpsUrl(url)) {
    return false
  }
  const trimmed = url.trim()
  // #ifdef APP-PLUS
  try {
    const plusObj = (globalThis as { plus?: { runtime?: { openURL?: (target: string) => void } } })
      .plus
    if (plusObj?.runtime?.openURL) {
      plusObj.runtime.openURL(trimmed)
      return true
    }
  } catch {
    // 回退至剪贴板复制
  }
  return copyUrlFallback(trimmed)
  // #endif
  // #ifdef H5
  try {
    if (typeof window !== 'undefined' && typeof window.open === 'function') {
      window.open(trimmed, '_blank', 'noopener,noreferrer')
      return true
    }
  } catch {
    // 回退至剪贴板复制
  }
  return copyUrlFallback(trimmed)
  // #endif
  return copyUrlFallback(trimmed)
}
