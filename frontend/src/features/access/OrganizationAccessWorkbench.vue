<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { onMounted, onUnmounted } from 'vue'
import { accessRoles } from './useProjectAccess'
import { useOrganizationAccess } from './useOrganizationAccess'
const props = defineProps<{ getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ changed: [] }>()
const work = useOrganizationAccess(props.getCsrf, () => emit('changed'))
const { organizations, organizationId, organization, members, organizationPage, organizationNext,
  memberPage, memberNext, busy, error, notice, member, creation, revokeReason } = work
onMounted(work.refresh)
onUnmounted(work.clear)
</script>

<template>
  <section v-if="organizations.some(row => row.can_manage)" class="organization-access" aria-label="组织与项目管理">
    <div class="panel-heading"><h3>组织与项目管理</h3><button :disabled="busy" @click="work.refresh">刷新组织</button></div>
    <p v-if="error" role="alert">{{ error }}</p><p v-if="notice" role="status">{{ notice }}</p>
    <LoadingPulse v-if="busy" label="正在处理组织数据…" />
    <label>管理组织<select v-model="organizationId" aria-label="管理组织" :disabled="busy" @change="work.changeOrganization"><option v-for="row in organizations.filter(row => row.can_manage)" :key="row.id" :value="String(row.id)">{{ row.name }}</option></select></label>
    <nav aria-label="组织目录分页"><button :disabled="busy || organizationPage === 1" @click="organizationPage--; work.refresh()">上一页</button><span>第 {{ organizationPage }} 页</span><button :disabled="busy || !organizationNext" @click="organizationPage++; work.refresh()">下一页</button></nav>
    <template v-if="organization">
      <form @submit.prevent="work.createProject"><fieldset :disabled="busy || !work.policyVersion.value">
        <legend>创建项目</legend>
        <p>指定两位独立的受管组织成员。初始授予项目管理与安全审批动作；原文查询需要另外申请。不能任命自己。</p>
        <label>项目名称<input v-model="creation.name" maxlength="200" required></label>
        <label>项目安全标签<select v-model.number="creation.security_level" aria-label="项目安全标签"><option :value="0">公开</option><option :value="1">内部</option><option :value="2">受限</option><option :value="3">严格受限</option></select></label>
        <label>项目管理员编号<input v-model.number="creation.manager_id" type="number" min="1" required></label>
        <label>项目安全审批人编号<input v-model.number="creation.security_id" type="number" min="1" required></label>
        <label><input v-model="creation.allow_access_requests" type="checkbox">允许本组织成员发现项目并申请权限</label>
        <label>创建项目原因<textarea v-model="creation.reason" maxlength="500" required></textarea></label>
        <button type="submit">创建项目</button>
      </fieldset></form>
      <h4>受管组织成员</h4>
      <label>组织撤销原因<textarea v-model="revokeReason" maxlength="500" :disabled="busy"></textarea></label>
      <article v-for="row in members" :key="row.subject_id">
        <strong>{{ row.username }} · #{{ row.subject_id }}</strong>
        <p>{{ accessRoles[row.role] }} · 等级 {{ row.clearance }} · {{ row.denied ? '已撤销' : '组织成员记录' }} · {{ row.expires_at ? new Date(row.expires_at).toLocaleString() : '长期' }}</p>
        <button v-if="row.can_manage" :disabled="busy" @click="work.editMember(row)">修改组织成员</button>
        <button v-if="row.can_manage && !row.denied" :disabled="busy" @click="work.revoke(row)">撤销组织成员</button>
      </article>
      <nav aria-label="组织成员分页"><button :disabled="busy || memberPage === 1" @click="memberPage--; work.loadMembers()">上一页</button><span>第 {{ memberPage }} 页</span><button :disabled="busy || !memberNext" @click="memberPage++; work.loadMembers()">下一页</button></nav>
      <form @submit.prevent="work.saveMember"><fieldset :disabled="busy || !work.policyVersion.value">
        <legend>设置组织成员</legend>
        <p>只处理已有受管账号的组织资格。组织共用库按角色继承；项目受限库仍需独立批准。组织撤销会阻断其下属项目访问。</p>
        <label>组织成员用户编号<input v-model.number="member.subject_id" type="number" min="1" required></label>
        <label>组织角色<select v-model="member.role" aria-label="组织角色"><option v-for="(label, role) in accessRoles" :key="role" :value="role">{{ label }}</option></select></label>
        <label>组织授权等级<select v-model.number="member.clearance" aria-label="组织授权等级"><option :value="0">公开</option><option :value="1">内部</option><option :value="2">受限</option><option :value="3">严格受限</option></select></label>
        <label>组织成员到期时间<input v-model="member.expires_at" type="datetime-local"></label>
        <label>组织授权原因<textarea v-model="member.reason" maxlength="500" required></textarea></label>
        <button type="submit">保存组织成员</button><button type="button" @click="work.resetMember">清空成员表单</button>
      </fieldset></form>
    </template>
  </section>
</template>

<style scoped>
.organization-access { display: grid; gap: 12px; border-bottom: 1px solid var(--border-color, var(--mra-border)); padding-bottom: 16px; }
.organization-access label { display: grid; gap: 6px; }
.organization-access fieldset { min-width: 0; border: 0; padding: 0; }
.organization-access form > fieldset { display: grid; gap: 12px; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); }
.organization-access input, .organization-access textarea, .organization-access select { max-width: 100%; box-sizing: border-box; }
.organization-access nav { display: flex; gap: 12px; align-items: center; }
.organization-access article { overflow-wrap: anywhere; }
</style>
