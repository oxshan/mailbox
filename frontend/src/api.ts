export type SourceKind = 'addy' | 'duck'

export interface Mailbox {
  address: string
  domain: string
  source: number | null
  account: number | null
  source_kind: SourceKind | 'domain' | 'outlook'
  source_name: string | null
  active: boolean
  scenario: string | null
  scenario_name: string | null
  created_at: number
  mail_count: number
  last_mail_at: number | null
}

export interface Mail {
  id: number
  address: string
  from: string
  subject: string
  body: string
  html: string
  headers: string
  verify_code: string | null
  received_at: number
  read: boolean
}

export interface Stats {
  domains: number
  sources: number
  accounts: number
  mailboxes: number
  mails: number
  mails_24h: number
  codes: number
}

export type TemplateMode = 'placeholder' | 'regex'

export interface TemplateInput {
  name: string
  mode: TemplateMode
  pattern: string
  sample: string
}

export interface Template extends TemplateInput {
  id: number
  scenario_count: number
  created_at: number
}

export interface ScenarioInput {
  name: string
  key: string
  domain_ids: number[]
  source_ids: number[]
  template_id: number | null
}

export interface Scenario extends ScenarioInput {
  id: number
  domains: string[]
  sources: string[]
  template_name: string | null
  mailbox_count: number
  created_at: number
}

export interface Domain {
  id: number
  name: string
  enabled: boolean
  subdomains: boolean
  note: string
  mailbox_count: number
  scenario_count: number
  created_at: number
}

export interface DomainCheck {
  status: 'ok' | 'missing' | 'unverified' | 'mismatch' | 'error'
  message: string
  mx: string[]
}

export interface SendInput {
  from: string
  from_name: string
  to: string
  subject: string
  text: string
}

export interface SentMail {
  id: number
  from: string
  to: string
  subject: string
  body: string
  status: 'sent' | 'failed'
  error: string
  kind: 'send' | 'forward'
  created_at: number
}

export interface Forward {
  id: number
  address: string
  enabled: boolean
  note: string
  created_at: number
}

export type SourceCapability = 'create' | 'toggle' | 'delete'

export interface SourceInput {
  kind: SourceKind
  name: string
  token: string
  collector: string
  alias_domain: string
  alias_format: string
  note: string
}

export interface Source extends Omit<SourceInput, 'token'> {
  id: number
  token_mask: string
  enabled: boolean
  capabilities: SourceCapability[]
  mailbox_count: number
  scenario_count: number
  created_at: number
}

export interface SourceCheck {
  status: 'ok' | 'pending' | 'unknown' | 'error'
  message: string
}

export interface Account {
  id: number
  kind: 'outlook'
  address: string
  client_id: string
  token_mask: string
  enabled: boolean
  note: string
  status: '' | 'ok' | 'error'
  error: string
  channel: '' | 'graph' | 'imap'
  synced_at: number | null
  mail_count: number
  source_count: number
  created_at: number
}

export interface AccountAuthorization {
  id: string
  user_code: string
  verification_uri: string
  expires_in: number
  interval: number
}

export interface AccountSync {
  fetched: number
  new: number
  channel: string
}

export interface ApiKeyItem {
  id: number
  name: string
  key_prefix: string
  key: string
  enabled: boolean
  last_used_at: number | null
  created_at: number
}

export class UnauthorizedError extends Error {}

const TOKEN_STORAGE = 'mailbox_jwt_token'

export const getToken = () => localStorage.getItem(TOKEN_STORAGE) ?? ''
export const setToken = (token: string) => localStorage.setItem(TOKEN_STORAGE, token)
export const clearToken = () => localStorage.removeItem(TOKEN_STORAGE)

const paging = (limit: number, offset: number) => ({ limit: String(limit), offset: String(offset) })

interface RequestOptions {
  method?: string
  params?: Record<string, string>
  body?: unknown
  auth?: boolean
}

async function request<T>(
  path: string,
  { method = 'GET', params = {}, body, auth = true }: RequestOptions = {},
): Promise<T> {
  const query = new URLSearchParams(params).toString()
  const headers: Record<string, string> = {}
  if (auth && getToken()) headers['Authorization'] = `Bearer ${getToken()}`
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const response = await fetch(`/api/${path}${query ? `?${query}` : ''}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (response.status === 401) throw new UnauthorizedError('登录已过期或凭据无效')
  const reply: { code: number; msg: string; data: T } = await response.json()
  if (reply.code !== 0) throw new Error(reply.msg || `请求失败 (${response.status})`)
  return reply.data
}

export const api = {
  login: (username: string, password: string) =>
    request<{ token: string; username: string; expires_at: number }>('auth/login', {
      method: 'POST',
      body: { username, password },
      auth: false,
    }),
  me: () => request<{ username: string }>('auth/me'),

  apiKeys: () => request<{ api_keys: ApiKeyItem[] }>('api-keys').then((r) => r.api_keys),
  createApiKey: (name: string) =>
    request<{ api_key: ApiKeyItem; key: string }>('api-keys', { method: 'POST', body: { name } }),
  updateApiKey: (id: number, changes: { enabled?: boolean; name?: string }) =>
    request<{ id: number }>(`api-keys/${id}`, { method: 'PATCH', body: changes }),
  deleteApiKey: (id: number) => request<{ id: number }>(`api-keys/${id}`, { method: 'DELETE' }),

  openApiSpec: async (): Promise<Record<string, unknown>> => {
    const response = await fetch('/api/docs/openapi.json', {
      headers: getToken() ? { Authorization: `Bearer ${getToken()}` } : {},
    })
    if (response.status === 401) throw new UnauthorizedError('登录已过期或凭据无效')
    if (!response.ok) throw new Error(`加载文档失败 (${response.status})`)
    return response.json()
  },

  domains: () => request<{ domains: Domain[] }>('domains').then((r) => r.domains),
  createDomain: (name: string, note: string, subdomains: boolean) =>
    request<{ id: number }>('domains', { method: 'POST', body: { name, note, subdomains } }),
  updateDomain: (id: number, changes: { enabled?: boolean; subdomains?: boolean; note?: string }) =>
    request<{ id: number }>(`domains/${id}`, { method: 'PUT', body: changes }),
  deleteDomain: (id: number) => request<{ id: number }>(`domains/${id}`, { method: 'DELETE' }),
  checkDomain: (name: string) => request<DomainCheck>('domains/check', { method: 'POST', body: { name } }),
  stats: () => request<Stats>('stats'),
  mailboxes: (q: string, limit: number, offset: number) =>
    request<{ mailboxes: Mailbox[]; total: number }>('mailboxes', {
      params: { ...(q ? { q } : {}), ...paging(limit, offset) },
    }),
  mails: (address: string, limit: number, offset: number) =>
    request<{ mails: Mail[]; total: number }>('mails', {
      params: { ...(address ? { address } : {}), ...paging(limit, offset) },
    }),
  markRead: (id: number) => request<{ id: number }>(`mails/${id}/read`, { method: 'POST' }),
  createMailbox: (scenario: string, source: number | null) =>
    request<Mailbox>('mailboxes', { method: 'POST', body: source === null ? { scenario } : { scenario, source } }),
  setMailboxActive: (address: string, active: boolean) =>
    request<{ synced: boolean }>(`mailboxes/${encodeURIComponent(address)}`, { method: 'PUT', body: { active } }),
  deleteMailbox: (address: string) =>
    request<{ synced: boolean }>(`mailboxes/${encodeURIComponent(address)}`, { method: 'DELETE' }),

  sources: () => request<{ sources: Source[] }>('sources').then((r) => r.sources),
  createSource: (input: SourceInput) => request<{ id: number }>('sources', { method: 'POST', body: input }),
  updateSource: (id: number, changes: Partial<SourceInput> & { enabled?: boolean }) =>
    request<{ id: number }>(`sources/${id}`, { method: 'PUT', body: changes }),
  deleteSource: (id: number) => request<{ id: number }>(`sources/${id}`, { method: 'DELETE' }),
  checkSource: (id: number) => request<SourceCheck>(`sources/${id}/check`, { method: 'POST' }),

  sent: (limit: number, offset: number) =>
    request<{ configured: boolean; mails: SentMail[]; total: number }>('sent', { params: paging(limit, offset) }),
  send: (input: SendInput) => request<{ id: number }>('send', { method: 'POST', body: input }),

  forwards: () => request<{ configured: boolean; hourly_limit: number; forwards: Forward[] }>('forwards'),
  createForward: (address: string, note: string) =>
    request<{ id: number }>('forwards', { method: 'POST', body: { address, note } }),
  updateForward: (id: number, changes: { enabled?: boolean; note?: string }) =>
    request<{ id: number }>(`forwards/${id}`, { method: 'PUT', body: changes }),
  deleteForward: (id: number) => request<{ id: number }>(`forwards/${id}`, { method: 'DELETE' }),

  accounts: () => request<{ accounts: Account[] }>('accounts').then((r) => r.accounts),
  importAccounts: (text: string) =>
    request<{ added: string[]; skipped: string[] }>('accounts', { method: 'POST', body: { text } }),
  updateAccount: (id: number, changes: { enabled?: boolean; note?: string; client_id?: string; refresh_token?: string }) =>
    request<{ id: number }>(`accounts/${id}`, { method: 'PUT', body: changes }),
  deleteAccount: (id: number) => request<{ id: number }>(`accounts/${id}`, { method: 'DELETE' }),
  startAuthorization: () =>
    request<AccountAuthorization>('accounts/authorize', { method: 'POST', body: {} }),
  checkAuthorization: (id: string) =>
    request<{ status: 'pending' | 'done'; address?: string; added?: boolean }>('accounts/authorize', {
      method: 'POST',
      body: { id },
    }),
  authorizationLink: () =>
    request<{ url: string; redirect_uri: string; expires_in: number }>('accounts/callback', {
      method: 'POST',
      body: {},
    }),
  submitCallback: (callback_url: string) =>
    request<{ status: 'done'; address: string; added: boolean }>('accounts/callback', {
      method: 'POST',
      body: { callback_url },
    }),
  syncAccount: (id: number) => request<AccountSync>(`accounts/${id}/sync`, { method: 'POST' }),

  scenarios: () => request<{ scenarios: Scenario[] }>('scenarios').then((r) => r.scenarios),
  saveScenario: (input: ScenarioInput, id?: number) =>
    request<{ id: number }>(id ? `scenarios/${id}` : 'scenarios', { method: id ? 'PUT' : 'POST', body: input }),
  deleteScenario: (id: number) => request<{ id: number }>(`scenarios/${id}`, { method: 'DELETE' }),

  templates: () => request<{ templates: Template[] }>('templates').then((r) => r.templates),
  saveTemplate: (input: TemplateInput, id?: number) =>
    request<{ id: number }>(id ? `templates/${id}` : 'templates', { method: id ? 'PUT' : 'POST', body: input }),
  deleteTemplate: (id: number) => request<{ id: number }>(`templates/${id}`, { method: 'DELETE' }),
  testTemplate: (input: Pick<TemplateInput, 'mode' | 'pattern' | 'sample'>) =>
    request<{ verify_code: string | null }>('templates/test', { method: 'POST', body: input }).then(
      (r) => r.verify_code,
    ),
}
