<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { computed, onUnmounted, ref, watch } from 'vue'
import { useModelConfigurations, type ModelPreset, type ModelPurpose } from './useModelConfigurations'
import ModelCatalogPickerDialog from './ModelCatalogPickerDialog.vue'
import WorkspaceReadiness from './WorkspaceReadiness.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { cardTilt as vCardTilt } from '../../ui/motionDirectives'

const props = defineProps<{ getCsrf: () => Promise<Record<string, string>>; ownerId?: number; libraryId?: number | null }>()
const emit = defineEmits<{ changed: []; 'identity-expired': [] }>()
const readinessVersion = ref(0)
const work = useModelConfigurations(props.getCsrf, {
  changed: () => { readinessVersion.value++; emit('changed') }, identityExpired: () => emit('identity-expired'),
})
const { purpose, profiles, models, modelOptions, busy, error, notice, form, overview, overviewState, overviewComplete, presets, batchProgress } = work

const purposeLabels: Array<{ id: ModelPurpose; label: string; short: string }> = [
  { id: 'chat', label: '对话模型', short: '对话' },
  { id: 'embedding', label: 'Embedding 模型', short: '向量' },
  { id: 'classification', label: '分类模型', short: '分类' },
  { id: 'graph', label: '图谱抽取模型', short: '图谱' },
  { id: 'rerank', label: '重排模型', short: '重排' },
]
const allPurposes = computed(() => purposeLabels.filter(item => work.enabledPurposes.value.includes(item.id))
  .map(item => {
    const card = work.modelCard(item.id)
    // Keep deployment details in the full label, outside the single-line overview.
    const name = card.managed ? card.label.replace(/ GPU BF16$/, '') || card.label : card.label
    return { ...item, card, name }
  }))
const embedding = computed(() => purpose.value === 'embedding' && overviewState.value.embedding === 'ready'
  ? overview.value.embedding?.effectiveEmbedding : undefined)
const { managedEmbedding } = work
const selectedLabel = computed(() => managedEmbedding.value?.label
  ?? (form.value.model ? work.modelLabel(form.value.model) : embedding.value?.label))
const profileCount = computed(() => managedEmbedding.value
  ? Number(managedEmbedding.value.status === 'configured') : profiles.value.length)

const purposeNote: Record<ModelPurpose, string> = {
  chat: '填写 API 地址与 Key，点击「获取并选择模型」弹出列表批量勾选；选中的都会验证开放并出现在聊天模型菜单中。',
  embedding: '',
  classification: '用于上传后的自动归属分类；未启用时沿用对话模型。',
  graph: '北京时间 22:00 至次日 06:00 抽取实体、别名与关系，合并重复实体。文件内容会发送到该模型，停用后停止抽取。',
  rerank: '检索时对候选证据重新排序，只把最相关的若干条交给对话模型；未启用时按混合检索原顺序。',
}
const purposeTag: Record<ModelPurpose, string> = {
  chat: '对话生成', embedding: '向量检索', classification: '归属分类', graph: '图谱抽取', rerank: '证据重排',
}

const catalogOpen = ref(false)
const savingPreset = ref(false)
const presetName = ref('')
const renamingId = ref<string | null>(null)
const renamingName = ref('')
const showLegacySelect = ref(false)
watch([purpose, () => props.ownerId, managedEmbedding], () => { showLegacySelect.value = false; catalogOpen.value = false })

const sortedProfiles = computed(() => {
  if (managedEmbedding.value) return []
  return [...profiles.value].sort((a, b) => {
    const score = (id: number) => work.isCurrent(id) ? 0 : (purpose.value === 'chat' && work.isOpen(id) ? 1 : 2)
    return score(a.id) - score(b.id)
  })
})

function hostOf(url: string) {
  try { return new URL(url).host } catch { return url }
}

async function fetchAndOpenCatalog() {
  if (managedEmbedding.value) return work.testConnection()
  if (busy.value || !form.value.endpoint.trim()) return
  const beforeModels = models.value
  await work.testConnection()
  if (models.value.length && !error.value) {
    if (models.value !== beforeModels || !work.isRegistered(form.value.model)) {
      catalogOpen.value = true
    }
  }
}

async function applyCatalogSelection(selectedModels: string[], defaultModel: string | null) {
  const result = await work.applyBatchSelection(selectedModels, defaultModel)
  if (result && result.failed.length === 0) {
    catalogOpen.value = false
  }
}

function submitSavePreset() {
  if (!presetName.value.trim()) return
  work.saveCurrentPreset(presetName.value)
  presetName.value = ''
  savingPreset.value = false
}

function startRename(preset: ModelPreset) {
  renamingId.value = preset.id
  renamingName.value = preset.name
}

function commitRename(id: string) {
  if (renamingName.value.trim()) work.renamePreset(id, renamingName.value)
  renamingId.value = null
  renamingName.value = ''
}

function presetSummary(preset: ModelPreset) {
  const parts: string[] = []
  if (preset.bindings.chat) parts.push(`对话: ${preset.bindings.chat.label}`)
  if (preset.openChatProfileIds.length > 1) parts.push(`+${preset.openChatProfileIds.length - 1} 开放`)
  if (preset.bindings.embedding && !work.skipPresetBinding('embedding')) parts.push(`向量: ${preset.bindings.embedding.label}`)
  if (preset.bindings.rerank) parts.push(`重排: ${preset.bindings.rerank.label}`)
  if (preset.bindings.graph) parts.push(`图谱: ${preset.bindings.graph.label}`)
  return parts.join(' · ') || '空搭配'
}

function isPresetActive(preset: ModelPreset) {
  if (!overviewComplete.value) return false
  const keys = allPurposes.value.map(p => p.id).filter(k => !work.skipPresetBinding(k))
  const hasAny = keys.some(k => !!preset.bindings[k])
  if (!hasAny) return false
  return keys.every(k => {
    const target = preset.bindings[k]
    const current = overview.value[k]?.activeProfile ?? null
    return (target?.profile_id ?? null) === (current?.id ?? null)
  })
}

async function refreshAll() {
  readinessVersion.value++
  await Promise.all([work.refresh(), work.loadAllPurposesOverview(purpose.value)])
}

watch(() => props.ownerId, () => {
  work.clear()
  work.loadPresets(props.ownerId)
  void refreshAll()
}, { immediate: true, flush: 'sync' })

onUnmounted(() => {
  catalogOpen.value = false
  work.clear()
})
</script>

<template>
  <section class="model-configurations" aria-label="模型配置">
    <!-- 顶部全景：当前 5 用途搭配与一键切换方案 -->
    <section class="model-card model-preset-hub" aria-label="当前模型搭配方案">
      <div class="preset-hub-head">
        <div>
          <h2>当前模型搭配</h2>
          <p class="muted preset-hub-sub">点击下方模块快速配置，或保存整组搭配以便一键切换。</p>
        </div>
        <div class="preset-hub-actions">
          <button v-if="!savingPreset" type="button" class="secondary" :disabled="busy || !overviewComplete" @click="savingPreset = true">
            保存当前搭配
          </button>
          <form v-else class="preset-save-inline" @submit.prevent="submitSavePreset">
            <input v-model="presetName" type="text" maxlength="60" placeholder="搭配名称，如：日常主力" aria-label="搭配方案名称" required>
            <button type="submit" class="primary" :disabled="busy || !overviewComplete">保存</button>
            <button type="button" class="quiet" @click="savingPreset = false; presetName = ''">取消</button>
          </form>
          <button type="button" class="ws-icon-button model-refresh" aria-label="刷新" title="刷新" :disabled="busy" @click="refreshAll"><UiIcon name="refresh" /></button>
        </div>
      </div>

      <div class="overview-grid ws-stagger" role="group" aria-label="各用途当前绑定">
        <button v-for="item in allPurposes" :key="item.id" v-card-tilt="{ maxTilt: 6, shift: 3 }" type="button" class="overview-chip"
          :class="{ 'is-active': purpose === item.id, 'is-ready': item.card.configured }"
          @click="work.changePurpose(item.id)">
          <span class="overview-chip-top">
            <span class="overview-dot" aria-hidden="true"></span>
            <span class="overview-kind">{{ item.short }}</span>
            <span v-if="item.id === 'chat' && overviewState.chat === 'ready' && (overview.chat?.openCount ?? 0) > 0" class="overview-count">
              {{ overview.chat?.openCount }} 开放
            </span>
          </span>
          <strong class="overview-model" :title="item.card.label">{{ item.name }}</strong>
        </button>
      </div>

      <div v-if="presets.length" class="preset-list" aria-label="已保存的搭配方案">
        <div v-for="preset in presets" :key="preset.id" v-card-tilt="{ maxTilt: 4.5, shift: 2.5 }" class="preset-card" :class="{ 'is-current': isPresetActive(preset) }">
          <template v-if="renamingId === preset.id">
            <form class="preset-rename-form" @submit.prevent="commitRename(preset.id)">
              <input v-model="renamingName" type="text" maxlength="60" aria-label="重命名搭配方案" required>
              <button type="submit" class="quiet">保存</button>
              <button type="button" class="quiet" @click="renamingId = null">取消</button>
            </form>
          </template>
          <template v-else>
            <div class="preset-info">
              <div class="preset-title-row">
                <strong>{{ preset.name }}</strong>
                <span v-if="isPresetActive(preset)" class="ws-badge green">当前使用</span>
              </div>
              <small>{{ presetSummary(preset) }}</small>
            </div>
            <div class="preset-ops">
              <button type="button" class="quiet" :disabled="busy || isPresetActive(preset)" @click="work.applyPreset(preset)">
                {{ isPresetActive(preset) ? '已应用' : '切换' }}
              </button>
              <button type="button" class="quiet" :disabled="busy" @click="startRename(preset)">重命名</button>
              <button type="button" class="quiet danger" :disabled="busy" @click="work.deletePreset(preset.id)">删除</button>
            </div>
          </template>
        </div>
      </div>
    </section>

    <LoadingPulse v-if="busy && !catalogOpen" label="正在处理模型配置" />
    <p v-if="error" class="alert model-message" role="alert">{{ error }}</p>
    <p v-if="notice" class="notice model-message" role="status">{{ notice }}</p>

    <div class="model-layout">
      <div class="model-main">
        <section class="model-card" aria-labelledby="model-service-heading">
          <nav class="model-purposes-inline" aria-label="模型用途">
            <button v-for="item in allPurposes" :key="item.id" type="button" class="model-purpose-tab"
              :aria-pressed="purpose === item.id" :aria-current="purpose === item.id ? 'page' : undefined"
              @click="work.changePurpose(item.id)">
              {{ item.short }}
            </button>
          </nav>
          <div class="model-card-head">
            <div>
              <h2 id="model-service-heading">{{ allPurposes.find(p => p.id === purpose)?.label }} · 服务连接</h2>
              <p v-if="purposeNote[purpose]" class="muted model-note">{{ purposeNote[purpose] }}</p>
            </div>
            <span class="ws-badge">{{ purposeTag[purpose] }}</span>
          </div>

          <form @submit.prevent="work.save()">
            <fieldset :disabled="busy || overviewState[purpose] !== 'ready'">
              <div class="model-field-grid">
                <label>API 地址
                  <input v-if="managedEmbedding" type="url" readonly :placeholder="managedEmbedding.label ? '已配置' : '暂不可用'">
                  <input v-else v-model="form.endpoint" type="url" placeholder="https://api.example.com/v1" required maxlength="500" @input="work.credentialsChanged">
                </label>
                <label>API Key
                  <input v-if="managedEmbedding" type="password" readonly autocomplete="off" placeholder="••••••••">
                  <input v-else v-model="form.api_key" type="password" autocomplete="new-password" maxlength="4096"
                    :placeholder="form.profile_id ? '地址未变时留空保留已保存的 Key' : '服务无需认证时可留空'"
                    @input="work.credentialsChanged">
                </label>
              </div>

              <div class="model-fetch-bar">
                <div class="model-fetch-status">
                  <span v-if="managedEmbedding?.status === 'unavailable'" class="muted">暂不可用</span>
                  <span v-else-if="models.length" class="ws-badge green">已获取 {{ models.length }} 个模型</span>
                  <span v-else-if="selectedLabel" class="muted">已选模型 <strong>{{ selectedLabel }}</strong></span>
                  <span v-else class="muted">填好地址与 Key 后一键获取模型列表</span>
                </div>
                <div class="model-actions">
                  <button v-if="!managedEmbedding && models.length" type="button" class="secondary" @click="catalogOpen = true">打开模型勾选弹窗</button>
                  <button type="button" class="primary" :disabled="managedEmbedding ? !managedEmbedding.label : !form.endpoint.trim()" @click="fetchAndOpenCatalog">
                    {{ managedEmbedding || work.isRegistered(form.model) ? '测试连通性' : '获取并选择模型' }}
                  </button>
                </div>
              </div>

              <details v-if="!managedEmbedding" class="model-quick-manual" :open="showLegacySelect" @toggle="showLegacySelect = ($event.target as HTMLDetailsElement).open">
                <summary>单模型快速切换 / 已登记模型</summary>
                <div class="model-quick-body">
                  <label>模型
                    <select v-model="form.model" required :disabled="!modelOptions.length">
                      <option v-if="purpose === 'embedding'" value="">从 API 获取其他模型</option>
                      <option v-if="(purpose !== 'embedding' || form.model !== '') && !modelOptions.some(option => option.id === form.model)" :value="form.model">{{ work.modelLabel(form.model) || '请先获取模型' }}</option>
                      <option v-for="model in modelOptions" :key="model.id" :value="model.id">{{ model.label }}</option>
                    </select>
                  </label>
                  <div class="model-actions">
                    <button v-if="purpose === 'chat'" type="button" :disabled="!models.includes(form.model)" @click="work.save('open')">验证并开放</button>
                    <button class="secondary" type="submit" :disabled="!models.includes(form.model)">{{ purpose === 'chat' ? '验证并设为默认' : '验证并启用' }}</button>
                  </div>
                </div>
              </details>
            </fieldset>
          </form>
        </section>

        <section v-if="profileCount && overviewState[purpose] === 'ready'" class="model-card" aria-labelledby="model-profiles-heading">
          <div class="model-card-head">
            <h2 id="model-profiles-heading">{{ purpose === 'chat' ? '已保存与已开放模型' : '已保存的模型' }}</h2>
            <span class="muted model-count-note">共 {{ profileCount }} 项</span>
          </div>
          <ul class="model-profiles" aria-label="已保存的模型">
            <li v-if="managedEmbedding?.status === 'configured'" class="is-current">
              <div class="model-profile-info">
                <span class="model-profile-name">
                  <strong>{{ managedEmbedding.label }}</strong>
                  <small class="ws-badge green">当前启用</small>
                </span>
              </div>
            </li>
            <li v-for="profile in sortedProfiles" :key="profile.id" :class="{ 'is-current': !work.skipPresetBinding(purpose) && work.isCurrent(profile.id) }">
              <div class="model-profile-info">
                <span class="model-profile-name">
                  <strong>{{ profile.label }}</strong>
                  <small v-if="embedding?.status === 'unavailable' && work.isCurrent(profile.id)" class="ws-badge">暂不可用</small>
                  <small v-else class="ws-badge" :class="work.isCurrent(profile.id) ? 'green' : purpose === 'chat' && work.isOpen(profile.id) ? 'blue' : ''">
                    {{ work.isCurrent(profile.id) ? (purpose === 'chat' ? '当前默认' : '当前启用') : purpose === 'chat' && work.isOpen(profile.id) ? '已开放' : '未启用' }}
                  </small>
                </span>
                <small class="model-profile-meta">{{ hostOf(profile.endpoint) }} · {{ profile.model }}</small>
              </div>
              <div class="model-actions">
                <button type="button" class="quiet" :disabled="busy" @click="work.copy(profile)">填入编辑</button>
                <button v-if="purpose === 'chat' && !work.isOpen(profile.id)" type="button" class="quiet" :disabled="busy" @click="work.operate(profile, 'open')">验证并开放</button>
                <button v-if="!work.isCurrent(profile.id)" type="button" class="quiet" :disabled="busy" @click="work.operate(profile, 'activate')">{{ purpose === 'chat' ? '设为默认' : '启用' }}</button>
                <button v-if="purpose === 'chat' ? work.isOpen(profile.id) || work.isCurrent(profile.id) : work.isCurrent(profile.id)" type="button" class="quiet danger" :disabled="busy" @click="work.operate(profile, 'disable')">停用</button>
              </div>
            </li>
          </ul>
        </section>
      </div>

      <aside class="model-card model-aside">
        <WorkspaceReadiness :key="readinessVersion" :owner-id="props.ownerId" @identity-expired="emit('identity-expired')" />
        <p class="model-aside-note"><UiIcon name="shield" /><span>保存配置与部署检查分开呈现；搭配方案仅记录模型引用与开放列表，不保存 API Key。</span></p>
      </aside>
    </div>

    <ModelCatalogPickerDialog
      :open="catalogOpen"
      :purpose="purpose"
      :endpoint="form.endpoint"
      :catalog="models"
      :profiles="profiles"
      :is-open="work.isOpen"
      :is-current="id => !work.skipPresetBinding(purpose) && work.isCurrent(id)"
      :busy="busy"
      :progress="batchProgress"
      :model-label="work.modelLabel"
      @close="catalogOpen = false"
      @confirm="applyCatalogSelection"
    />
  </section>
</template>

<style scoped>
.model-configurations { display: grid; gap: 18px; }
.model-preset-hub { display: grid; gap: 14px; }
.preset-hub-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }
.preset-hub-head h2 { margin: 0; font-size: 15px; font-weight: 600; }
.preset-hub-sub { margin: 3px 0 0; font-size: 12.5px; }
.preset-hub-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.preset-save-inline { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.preset-save-inline input { width: 180px; }
.overview-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; }
.conversation-shell .overview-chip {
  display: grid; grid-template-columns: minmax(0, max-content); gap: 6px; align-content: start; justify-content: center; justify-items: start; min-width: 0; min-height: 64px;
  padding: 11px 13px; border: 1px solid color-mix(in srgb, var(--border) 78%, transparent);
  border-radius: 12px; background: color-mix(in srgb, var(--surface2) 55%, var(--surface));
  color: var(--text); text-align: left;
  transition: border-color .2s var(--ease), background-color .2s var(--ease), transform .14s var(--ease);
}
.conversation-shell .overview-chip:hover { border-color: color-mix(in srgb, var(--primary) 35%, var(--border)); background: var(--surface2); }
.conversation-shell .overview-chip.is-active {
  border-color: color-mix(in srgb, var(--primary) 55%, transparent);
  background: color-mix(in srgb, var(--primary-soft) 78%, var(--surface));
}
.overview-chip-top { display: flex; align-items: center; gap: 6px; width: 100%; font-size: 11.5px; color: var(--muted); }
.overview-dot { width: 6px; height: 6px; border-radius: 50%; background: color-mix(in srgb, var(--muted) 42%, transparent); flex: none; }
.overview-chip.is-ready .overview-dot { background: var(--green); }
.overview-count { margin-left: auto; font-size: 10.5px; color: var(--primary); font-variant-numeric: tabular-nums; }
.overview-model {
  width: 100%; min-width: 0; font-size: 12.5px; font-weight: 600;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.preset-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px; padding-top: 6px; border-top: 1px solid color-mix(in srgb, var(--border) 70%, transparent); }
.preset-card {
  display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--border) 78%, transparent); border-radius: 11px;
  background: var(--surface);
}
.preset-card.is-current { border-color: color-mix(in srgb, var(--green) 42%, transparent); background: color-mix(in srgb, var(--green) 5%, var(--surface)); }
.preset-info { display: grid; gap: 2px; min-width: 0; }
.preset-title-row { display: flex; align-items: center; gap: 6px; min-width: 0; }
.preset-title-row strong { font-size: 13px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.preset-info small { font-size: 11.5px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.preset-ops { display: inline-flex; flex: none; align-items: center; gap: 2px; }
.preset-ops button { min-height: 28px; padding: 2px 8px; font-size: 12px; }
.preset-rename-form { display: flex; align-items: center; gap: 6px; width: 100%; }
.preset-rename-form input { flex: 1; height: 32px; }

.model-purposes-inline { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; margin: -4px 0 18px; padding-bottom: 12px; border-bottom: 1px solid color-mix(in srgb, var(--border) 75%, transparent); }
.conversation-shell .model-purpose-tab { min-height: 28px; height: 28px; padding: 0 11px; border: 0; border-radius: 999px; background: transparent; color: var(--muted); font-size: 12px; font-weight: 500; white-space: nowrap; transition: background-color .18s var(--ease), color .18s var(--ease); }
.conversation-shell .model-purpose-tab:hover:not(:disabled) { color: var(--text); background: var(--surface2); }
.conversation-shell .model-purpose-tab[aria-pressed="true"] { background: var(--primary-soft); color: var(--primary); font-weight: 600; }
.model-refresh { flex: none; border: 1px solid var(--border); background: var(--surface); }
.model-message { margin: 0; }
.model-layout { display: grid; grid-template-columns: minmax(0, 1fr) 310px; gap: 20px; align-items: start; }
.model-main { display: grid; gap: 18px; min-width: 0; }
.model-card { padding: 22px 24px; border-radius: 20px; background: var(--surface-elevated); backdrop-filter: blur(18px) saturate(1.3); -webkit-backdrop-filter: blur(18px) saturate(1.3); border: 1px solid var(--border); box-shadow: var(--mra-shadow-card); }
.model-card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 14px; }
.model-card h2 { margin: 0; font-size: 15px; font-weight: 600; }
.model-count-note { font-size: 12px; white-space: nowrap; }
.model-note { margin: 4px 0 0; font-size: 12.5px; }
.model-configurations fieldset { display: grid; gap: 16px; border: 0; padding: 0; margin: 0; min-width: 0; }
.model-field-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.model-configurations label { display: flex; flex-direction: column; gap: 7px; font-size: 12px; font-weight: 500; }
.model-configurations input, .model-configurations select { flex: none; width: 100%; height: 38px; min-height: 38px; box-sizing: border-box; font-size: 13px; }
.model-fetch-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
  padding: 12px 14px; border-radius: 11px; background: color-mix(in srgb, var(--surface2) 70%, var(--bg));
  border: 1px solid color-mix(in srgb, var(--border) 72%, transparent);
}
.model-fetch-status { font-size: 12.5px; }
.model-quick-manual { border-top: 1px solid color-mix(in srgb, var(--border) 68%, transparent); padding-top: 12px; }
.model-quick-manual summary { cursor: pointer; font-size: 12px; color: var(--muted); user-select: none; }
.model-quick-body { display: grid; gap: 12px; margin-top: 12px; }
.model-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.model-profiles { list-style: none; margin: 6px 0 0; padding: 0; }
.model-profiles li { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; justify-content: space-between; padding: 13px 10px; border-radius: 10px; border-top: 1px solid color-mix(in srgb, var(--border) 70%, transparent); transition: background-color .18s var(--ease); }
.model-profiles li:first-child { border-top: 0; }
.model-profiles li:hover { background: color-mix(in srgb, var(--surface2) 60%, transparent); }
.model-profiles li.is-current { background: color-mix(in srgb, var(--green) 5%, transparent); }
.model-profile-info { display: grid; gap: 3px; min-width: 0; flex: 1 1 220px; }
.model-profile-name { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.model-profile-name strong { font-size: 13.5px; font-weight: 550; }
.model-profile-meta { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.model-aside :deep(.workspace-readiness) { margin: 0; padding: 0; border: 0; }
.model-aside :deep(.readiness-heading h3) { margin: 0; font-size: 15px; }
.model-aside :deep(.workspace-readiness ul) { margin: 16px 0 0; padding: 14px 0 0; list-style: none; border-top: 1px solid var(--border); }
.model-aside :deep(.workspace-readiness li) { font-size: 12px; }
.model-aside :deep(.workspace-readiness li span) { display: inline-flex; margin-right: 6px; padding: 1px 7px; border-radius: 5px; background: var(--surface2); color: var(--muted); font-size: 10px; }
.model-aside-note { display: flex; align-items: flex-start; gap: 10px; margin: 18px 0 0; padding-top: 16px; border-top: 1px solid var(--border); color: var(--muted); font-size: 11.5px; line-height: 1.55; }
.model-aside-note .ws-icon { width: 15px; height: 15px; flex: none; margin-top: 2px; color: var(--green); }
@media (max-width: 1160px) { .overview-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 1080px) { .model-layout { grid-template-columns: 1fr; } }
@media (max-width: 720px) {
  .overview-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .model-field-grid { grid-template-columns: 1fr; }
}
</style>
