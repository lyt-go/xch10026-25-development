/** 层段补采闭环接口封装：补采回执、施工单材料交回、接件核对、审核验样、剖面提交。 */
import { request } from './client'

async function postJson<T = any>(path: string, body: Record<string, unknown> = {}): Promise<T> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  return (await response.json()) as T
}

async function getJson<T = any>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) {
    let detail = `接口返回 ${response.status}`
    try {
      const data = await response.json()
      detail = data?.detail || data?.message || detail
    } catch {
      /* ignore */
    }
    throw new Error(detail)
  }
  return (await response.json()) as T
}

export function fetchEastLineBundle(): Promise<any> {
  return getJson('/api/workflow/east-line')
}

export function fetchProfileWorkflow(profileId: number | string): Promise<any> {
  return getJson(`/api/workflow/profile/${profileId}`)
}

export function submitProfile(profileId: number | string, context: Record<string, unknown>): Promise<any> {
  return postJson(`/api/profile_section/${profileId}/submit`, context)
}

export function applySupplement(profileId: number | string, body: Record<string, unknown>): Promise<any> {
  return postJson(`/api/profile_section/${profileId}/supplement-apply`, body)
}

export function fetchStratumSupplement(stratumId: number | string): Promise<any> {
  return getJson(`/api/stratum_layer/${stratumId}/supplement`)
}

export function independentReview(stratumId: number | string, body: Record<string, unknown>): Promise<any> {
  return postJson(`/api/stratum_layer/${stratumId}/independent-review`, body)
}

export function fetchOrderMaterials(orderId: number | string): Promise<any> {
  return getJson(`/api/supplement_order/${orderId}/materials`)
}

export function returnMaterials(orderId: number | string, body: Record<string, unknown>): Promise<any> {
  return postJson(`/api/supplement_order/${orderId}/return-materials`, body)
}

export function receiveCheck(orderId: number | string, body: Record<string, unknown>): Promise<any> {
  return postJson(`/api/supplement_order/${orderId}/receive-check`, body)
}

export function inspectSamples(orderId: number | string, body: Record<string, unknown>): Promise<any> {
  return postJson(`/api/supplement_order/${orderId}/inspect-samples`, body)
}

export function pickupOrder(orderId: number | string, body: Record<string, unknown> = {}): Promise<any> {
  return postJson(`/api/supplement_order/${orderId}/pickup`, body)
}

export function rereportLayer(orderId: number | string, body: Record<string, unknown> = {}): Promise<any> {
  return postJson(`/api/supplement_order/${orderId}/rereport`, body)
}

export function fetchNotifications(channel?: string): Promise<any> {
  const query = channel ? `?channel=${encodeURIComponent(channel)}` : ''
  return getJson(`/api/notifications${query}`)
}

/** 通用动作接口（可带 context），用于新模块行内动作按钮。 */
export function runModuleActionWithContext(
  key: string,
  id: number | string,
  action: string,
  context: Record<string, unknown> = {},
): Promise<{ ok: boolean; message: string; entry?: any; data?: any }> {
  return postJson(`/api/${key}/${id}/actions`, { action, context })
}
