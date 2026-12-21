import { ElMessage } from 'element-plus/es/components/message/index'
import 'element-plus/es/components/message/style/css'
import { ElMessageBox } from 'element-plus/es/components/message-box/index'
import 'element-plus/es/components/message-box/style/css'

export function notifySuccess(message: string): void {
  ElMessage.success(message)
}

export function notifyError(message: string): void {
  ElMessage.error(message)
}

export function notifyWarning(message: string): void {
  ElMessage.warning(message)
}

export async function confirmAction(
  title: string,
  message: string,
  confirmText = '确认',
  type: 'warning' | 'info' = 'warning',
): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, title, {
      confirmButtonText: confirmText,
      cancelButtonText: '取消',
      type,
      closeOnClickModal: false,
    })
    return true
  } catch {
    return false
  }
}
