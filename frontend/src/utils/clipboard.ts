import { ElMessage } from 'element-plus/es/components/message/index'

/**
 * E50：全站统一文本剪贴板复制工具（同时兼容 HTTPS 与内网纯 HTTP IP 部署）。
 */
export async function copyText(
  text: string | null | undefined,
  label?: string,
): Promise<boolean> {
  const raw = String(text ?? '').trim()
  if (!raw) {
    ElMessage.warning('暂无可复制的文本内容')
    return false
  }

  const okMsg = label ? `已复制${label}` : '已复制到剪贴板'

  if (
    typeof window !== 'undefined' &&
    window.isSecureContext &&
    typeof navigator !== 'undefined' &&
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === 'function'
  ) {
    try {
      await navigator.clipboard.writeText(raw)
      ElMessage.success(okMsg)
      return true
    } catch {
      // 安全上下文权限受拒时自动回退 execCommand 方案
    }
  }

  if (typeof document === 'undefined' || !document.body) {
    ElMessage.error('当前环境不支持自动复制，请手动选中复制')
    return false
  }

  const ta = document.createElement('textarea')
  ta.value = raw
  ta.setAttribute('readonly', '')
  ta.style.position = 'fixed'
  ta.style.top = '-9999px'
  ta.style.left = '-9999px'
  ta.style.width = '2em'
  ta.style.height = '2em'
  ta.style.padding = '0'
  ta.style.border = 'none'
  ta.style.outline = 'none'
  ta.style.boxShadow = 'none'
  ta.style.background = 'transparent'
  ta.style.opacity = '0'
  document.body.appendChild(ta)

  const selection = document.getSelection()
  const prevRange = selection && selection.rangeCount > 0 ? selection.getRangeAt(0) : null

  let copied = false
  try {
    ta.focus({ preventScroll: true })
    ta.select()
    ta.setSelectionRange(0, raw.length)
    copied = Boolean(document.execCommand('copy'))
  } catch {
    copied = false
  } finally {
    document.body.removeChild(ta)
    if (selection && prevRange) {
      try {
        selection.removeAllRanges()
        selection.addRange(prevRange)
      } catch {
        // ignore selection restore error
      }
    }
  }

  if (copied) {
    ElMessage.success(okMsg)
    return true
  }
  ElMessage.error('复制失败，请手动选中文本复制')
  return false
}
