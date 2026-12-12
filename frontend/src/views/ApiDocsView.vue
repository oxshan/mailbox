<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, type ApiKeyItem } from '../api'
import Icon from '../Icon.vue'
import { copy, fail } from '../ui'

interface ParamDoc {
  name: string
  in: string
  required: boolean
  type: string
  description: string
}

interface EndpointDoc {
  method: string
  path: string
  summary: string
  description: string
  params: ParamDoc[]
  bodyFields: ParamDoc[]
}

const spec = ref<Record<string, unknown> | null>(null)
const apiKeys = ref<ApiKeyItem[]>([])
const loading = ref(false)
const selectedKey = ref('')
const showRawJson = ref(false)

const enabledKeys = computed(() => apiKeys.value.filter((k) => k.enabled && k.key))

const baseUrl = computed(() => {
  const servers = spec.value?.servers as Array<{ url?: string }> | undefined
  return servers?.[0]?.url || window.location.origin
})

const effectiveKey = computed(() => selectedKey.value.trim() || '<YOUR_API_KEY>')

const docsCurl = computed(
  () => `curl -s -H "X-API-Key: ${effectiveKey.value}" "${baseUrl.value}/open/v1/docs"`,
)

const rawJsonText = computed(() => (spec.value ? JSON.stringify(spec.value, null, 2) : ''))

function resolveSchema(schema: Record<string, unknown> | undefined): Record<string, unknown> {
  if (!schema) return {}
  if (typeof schema.$ref === 'string' && spec.value) {
    const parts = schema.$ref.replace(/^#\//, '').split('/')
    let cur: unknown = spec.value
    for (const part of parts) {
      if (cur && typeof cur === 'object') cur = (cur as Record<string, unknown>)[part]
    }
    return (cur as Record<string, unknown>) || {}
  }
  return schema
}

const endpoints = computed<EndpointDoc[]>(() => {
  const paths = (spec.value?.paths as Record<string, Record<string, Record<string, unknown>>>) || {}
  const list: EndpointDoc[] = []
  const order = ['get', 'post', 'put', 'patch', 'delete']
  for (const [path, methods] of Object.entries(paths)) {
    for (const method of order) {
      const op = methods[method]
      if (!op) continue
      const rawParams = (op.parameters as Array<Record<string, unknown>>) || []
      const params: ParamDoc[] = rawParams.map((p) => {
        const sc = resolveSchema(p.schema as Record<string, unknown>)
        return {
          name: String(p.name || ''),
          in: String(p.in || 'query'),
          required: Boolean(p.required),
          type: String(sc.type || 'string'),
          description: String(p.description || sc.description || ''),
        }
      })

      const bodyFields: ParamDoc[] = []
      const reqBody = op.requestBody as Record<string, unknown> | undefined
      const content = reqBody?.content as Record<string, Record<string, unknown>> | undefined
      const jsonSchema = resolveSchema(content?.['application/json']?.schema as Record<string, unknown>)
      const props = (jsonSchema.properties as Record<string, Record<string, unknown>>) || {}
      const reqSet = new Set((jsonSchema.required as string[]) || [])
      for (const [fname, fdef] of Object.entries(props)) {
        bodyFields.push({
          name: fname,
          in: 'body',
          required: reqSet.has(fname),
          type: String(fdef.type || 'any'),
          description: String(fdef.description || ''),
        })
      }

      list.push({
        method: method.toUpperCase(),
        path,
        summary: String(op.summary || ''),
        description: String(op.description || ''),
        params,
        bodyFields,
      })
    }
  }
  return list
})

function curlFor(ep: EndpointDoc) {
  const url = `${baseUrl.value}${ep.path}`
  const auth = `-H "X-API-Key: ${effectiveKey.value}"`
  if (ep.method === 'GET') return `curl -s ${auth} "${url}"`
  if (ep.method === 'DELETE') return `curl -s -X DELETE ${auth} "${url}"`
  if (ep.bodyFields.length) {
    const sample: Record<string, unknown> = {}
    for (const f of ep.bodyFields) {
      if (f.required) sample[f.name] = f.type === 'boolean' ? true : f.type === 'integer' ? 0 : ''
    }
    return `curl -s -X ${ep.method} ${auth} -H "Content-Type: application/json" -d '${JSON.stringify(sample)}' "${url}"`
  }
  return `curl -s -X ${ep.method} ${auth} "${url}"`
}

async function load() {
  loading.value = true
  try {
    const [loadedSpec, loadedKeys] = await Promise.all([api.openApiSpec(), api.apiKeys()])
    spec.value = loadedSpec
    apiKeys.value = loadedKeys
    const first = loadedKeys.find((k) => k.enabled && k.key)
    if (first && !selectedKey.value) selectedKey.value = first.key
  } catch (err) {
    fail(err, '加载文档失败')
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <header class="page-head">
    <h1>API 文档</h1>
    <span class="muted">对外接口 <code>/open/v1/</code> 的 OpenAPI 3.0 规范，支持 Agent 通过 API Key 直接拉取 JSON 文档</span>
  </header>

  <div class="docs-page">
  <section class="panel docs-hero">
    <div class="docs-hero-top">
      <div>
        <h2>Agent 快捷查询文档（JSON）</h2>
        <p class="muted">使用任意已启用的 API Key 请求 <code>GET /open/v1/docs</code>，即可获取完整 OpenAPI 3.0 JSON</p>
      </div>
      <div class="docs-hero-actions">
        <button class="btn primary" type="button" @click="copy(docsCurl, '已复制 Docs curl 命令')">
          <Icon name="copy" :size="14" /><span>一键复制 Docs curl</span>
        </button>
        <button class="btn" type="button" :disabled="!spec" @click="copy(rawJsonText, '已复制 OpenAPI JSON')">
          <span>复制 JSON</span>
        </button>
        <button class="btn" type="button" :disabled="!spec" @click="showRawJson = !showRawJson">
          <span>{{ showRawJson ? '收起 JSON' : '预览 JSON' }}</span>
        </button>
      </div>
    </div>

    <div class="docs-key-row">
      <label for="docs-key-select">选择 API Key（自动替换下方所有 curl 命令中的密钥）</label>
      <select id="docs-key-select" v-model="selectedKey">
        <option value="">使用占位符 (&lt;YOUR_API_KEY&gt;)</option>
        <option v-for="k in enabledKeys" :key="k.id" :value="k.key">
          {{ k.name }} ({{ k.key_prefix }})
        </option>
      </select>
    </div>

    <pre class="docs-code"><code>{{ docsCurl }}</code></pre>

    <pre v-if="showRawJson && spec" class="docs-json"><code>{{ rawJsonText }}</code></pre>
  </section>

  <section class="docs-list" aria-label="对外接口列表">
    <div v-if="loading && !endpoints.length" class="panel empty">
      <p>加载接口文档中…</p>
    </div>

    <article v-for="ep in endpoints" :key="`${ep.method}:${ep.path}`" class="panel docs-card">
      <div class="docs-card-head">
        <div class="docs-card-title">
          <span class="method-badge" :class="ep.method.toLowerCase()">{{ ep.method }}</span>
          <code class="docs-path">{{ ep.path }}</code>
          <span class="docs-summary">{{ ep.summary }}</span>
        </div>
        <button class="btn" type="button" @click="copy(curlFor(ep), `已复制 ${ep.method} ${ep.path} curl`)">
          <Icon name="copy" :size="13" /><span>复制 curl</span>
        </button>
      </div>

      <p v-if="ep.description" class="muted docs-desc">{{ ep.description }}</p>

      <div v-if="ep.params.length" class="docs-params">
        <div class="docs-section-label">路径 / 查询参数</div>
        <table class="table docs-table">
          <thead>
            <tr>
              <th>参数</th>
              <th>位置</th>
              <th>类型</th>
              <th>必填</th>
              <th>说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="p in ep.params" :key="`${p.in}-${p.name}`">
              <td><code>{{ p.name }}</code></td>
              <td>{{ p.in }}</td>
              <td><code>{{ p.type }}</code></td>
              <td>{{ p.required ? '是' : '否' }}</td>
              <td class="muted">{{ p.description || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="ep.bodyFields.length" class="docs-params">
        <div class="docs-section-label">JSON 请求体字段</div>
        <table class="table docs-table">
          <thead>
            <tr>
              <th>字段</th>
              <th>类型</th>
              <th>必填</th>
              <th>说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="f in ep.bodyFields" :key="f.name">
              <td><code>{{ f.name }}</code></td>
              <td><code>{{ f.type }}</code></td>
              <td>{{ f.required ? '是' : '否' }}</td>
              <td class="muted">{{ f.description || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </article>
  </section>
  </div>
</template>
