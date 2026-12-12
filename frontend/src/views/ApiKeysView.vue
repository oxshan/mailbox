<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { api, type ApiKeyItem } from '../api'
import Icon from '../Icon.vue'
import { copy, fail, formatTime, notify } from '../ui'

const keys = ref<ApiKeyItem[]>([])
const nameInput = ref('')
const creating = ref(false)
const visible = reactive<Record<number, boolean>>({})

async function load() {
  try {
    keys.value = await api.apiKeys()
  } catch (err) {
    fail(err, '加载失败')
  }
}

async function create() {
  const name = nameInput.value.trim()
  if (!name) return
  creating.value = true
  try {
    const result = await api.createApiKey(name)
    visible[result.api_key.id] = true
    nameInput.value = ''
    notify('API Key 已创建')
    await load()
  } catch (err) {
    fail(err, '创建失败')
  } finally {
    creating.value = false
  }
}

async function toggle(item: ApiKeyItem) {
  try {
    await api.updateApiKey(item.id, { enabled: !item.enabled })
    notify(item.enabled ? `已禁用 ${item.name}` : `已启用 ${item.name}`)
    await load()
  } catch (err) {
    fail(err, '操作失败')
  }
}

async function remove(item: ApiKeyItem) {
  if (!window.confirm(`确定删除 API Key「${item.name}」吗？删除后使用该 Key 的外部调用将立即失效。`)) return
  try {
    await api.deleteApiKey(item.id)
    delete visible[item.id]
    notify('已删除')
    await load()
  } catch (err) {
    fail(err, '删除失败')
  }
}

function toggleVisible(id: number) {
  visible[id] = !visible[id]
}

onMounted(load)
</script>

<template>
  <header class="page-head">
    <h1>API Key</h1>
    <span class="muted">管理对外开放接口（<code>/open/v1/</code>）的访问密钥，支持随时查看、复制、禁用或删除</span>
  </header>

  <div class="manage">
    <section class="panel" aria-label="API Key 列表">
      <div class="table-wrap">
        <table class="table">
          <thead>
            <tr>
              <th>名称</th>
              <th>API Key</th>
              <th>状态</th>
              <th>最近使用</th>
              <th>创建时间</th>
              <th class="actions">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in keys" :key="item.id">
              <td class="strong">{{ item.name }}</td>
              <td>
                <code class="key-code">{{ visible[item.id] && item.key ? item.key : item.key_prefix }}</code>
              </td>
              <td>
                <button
                  class="switch"
                  type="button"
                  role="switch"
                  :aria-checked="item.enabled"
                  :aria-label="`${item.name} 启用开关`"
                  @click="toggle(item)"
                >
                  <span class="knob"></span>
                </button>
                <span class="switch-label">{{ item.enabled ? '已启用' : '已禁用' }}</span>
              </td>
              <td class="time">{{ formatTime(item.last_used_at) }}</td>
              <td class="time">{{ formatTime(item.created_at) }}</td>
              <td class="actions">
                <button
                  v-if="item.key"
                  class="icon-btn"
                  type="button"
                  :title="visible[item.id] ? '隐藏' : '显示完整 Key'"
                  :aria-label="visible[item.id] ? `隐藏 ${item.name}` : `显示 ${item.name}`"
                  @click="toggleVisible(item.id)"
                >
                  <Icon :name="visible[item.id] ? 'eyeOff' : 'eye'" />
                </button>
                <button
                  v-if="item.key"
                  class="icon-btn"
                  type="button"
                  title="复制完整 Key"
                  :aria-label="`复制 ${item.name}`"
                  @click="copy(item.key, `已复制 ${item.name} 的 API Key`)"
                >
                  <Icon name="copy" />
                </button>
                <button
                  class="icon-btn danger"
                  type="button"
                  title="删除"
                  :aria-label="`删除 ${item.name}`"
                  @click="remove(item)"
                >
                  <Icon name="trash" />
                </button>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-if="!keys.length" class="empty">
          <Icon name="key" :size="28" />
          <p>还没有 API Key</p>
          <p>在右侧创建一个，即可调用 <code>/open/v1/</code> 对外接口和文档</p>
        </div>
      </div>
    </section>

    <form class="panel form" @submit.prevent="create">
      <div class="panel-head">
        <h2>新建 API Key</h2>
      </div>
      <div class="form-body">
        <div class="field">
          <label for="api-key-name">名称 / 备注</label>
          <input
            id="api-key-name"
            v-model="nameInput"
            required
            maxlength="64"
            placeholder="例如：agent-worker、注册脚本"
          />
        </div>
        <div class="field">
          <span class="label">使用说明</span>
          <p class="hint">
            调用 <code>/open/v1/*</code> 接口时，在请求头中携带 <code>X-API-Key: &lt;key&gt;</code> 或
            <code>Authorization: Bearer &lt;key&gt;</code>。可在列表随时显示、复制、禁用或删除。
          </p>
        </div>
        <div class="form-actions">
          <button class="btn primary" type="submit" :disabled="creating">{{ creating ? '创建中…' : '生成 API Key' }}</button>
        </div>
      </div>
    </form>
  </div>
</template>
