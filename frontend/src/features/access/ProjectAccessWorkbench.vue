<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { onMounted, onUnmounted } from 'vue'
import { useProjectAccess, accessActions, accessRoles, roleActions } from './useProjectAccess'
import OrganizationAccessWorkbench from './OrganizationAccessWorkbench.vue'
const props = defineProps<{ getCsrf: () => Promise<Record<string, string>> }>()
const work = useProjectAccess(props.getCsrf)
const { projects, requests, members, projectId, project, busy, error, notice, application, member,
  projectPage, requestPage, memberPage, projectNext, requestNext, memberNext, decisionReason,
  libraries, libraryPage, libraryNext, libraryDraft, libraryEdit, selectedLibrary, libraryMembers,
  libraryMemberPage, libraryMemberNext, libraryMember } = work
onMounted(work.refresh)
onUnmounted(work.clear)
</script>

<template>
  <section class="panel project-access" aria-label="项目申请与成员管理">
    <div class="panel-heading"><h2>项目申请与成员管理</h2><button type="button" :disabled="busy" @click="work.refresh">刷新</button></div>
    <p v-if="error" role="alert">{{ error }}</p><p v-if="notice" role="status">{{ notice }}</p>
    <LoadingPulse v-if="busy" label="正在处理权限数据…" />
    <OrganizationAccessWorkbench :get-csrf="props.getCsrf" @changed="work.refresh" />
    <label>项目<select v-model="projectId" aria-label="项目" :disabled="busy" @change="work.changeProject"><option value="">选择项目</option><option v-for="row in projects" :key="row.id" :value="String(row.id)">{{ row.name }}</option></select></label>
    <nav aria-label="项目目录分页"><button :disabled="busy || projectPage === 1" @click="projectPage--; work.refresh()">上一页</button><span>第 {{ projectPage }} 页</span><button :disabled="busy || !projectNext" @click="projectPage++; work.refresh()">下一页</button></nav>
    <p v-if="!projects.length && !busy">暂无可申请项目，请联系所属组织的管理员。</p>
    <form v-if="project" @submit.prevent="work.apply">
      <h3>申请项目权限</h3><p>每次申请一个动作，审批通过前不会获得权限。项目权限只继承到项目共用库。</p>
      <fieldset :disabled="busy">
        <label>角色<select v-model="application.requested_role" @change="application.action = roleActions[application.requested_role][0]"><option v-for="(label, role) in accessRoles" :key="role" :value="role">{{ label }}</option></select></label>
        <label>动作<select v-model="application.action"><option v-for="action in roleActions[application.requested_role]" :key="action" :value="action">{{ accessActions[action] }}</option></select></label>
        <label>权限等级<select v-model.number="application.clearance"><option :value="0">公开</option><option :value="1">内部</option><option :value="2">受限</option><option :value="3">严格受限</option></select></label>
        <label>到期时间（留空为长期）<input v-model="application.expires_at" type="datetime-local"></label>
        <label>申请理由<textarea v-model="application.reason" maxlength="500" required></textarea></label>
        <button type="submit">提交项目申请</button>
      </fieldset>
    </form>
    <h3>我的申请与待审批事项</h3>
    <label>审批或撤销说明<textarea v-model="decisionReason" maxlength="500" :disabled="busy"></textarea></label>
    <article v-for="row in requests" :key="row.id">
      <strong>申请 #{{ row.id }} · 用户 #{{ row.user_id }}</strong>
      <p>项目 #{{ row.project_id }} · {{ row.knowledge_base_id ? `知识库 #${row.knowledge_base_id}` : '项目共用范围' }} · {{ accessActions[row.action] }} · {{ accessRoles[row.requested_role] }} · 等级 {{ row.clearance }}</p>
      <p>{{ row.reason || '未填写理由' }} · 到期：{{ row.expires_at ? new Date(row.expires_at).toLocaleString() : '长期' }} · {{ row.status }}</p>
      <button v-if="row.can_approve" :disabled="busy" @click="work.decide(row, 'approve')">批准</button>
      <button v-if="row.can_reject" :disabled="busy" @click="work.decide(row, 'reject')">拒绝</button>
      <button v-if="row.can_cancel" :disabled="busy" @click="work.decide(row, 'cancel')">取消申请</button>
    </article>
    <p v-if="!requests.length && !busy">暂无权限申请。</p>
    <nav aria-label="全部权限申请分页"><button :disabled="busy || requestPage === 1" @click="requestPage--; work.refresh()">上一页</button><span>第 {{ requestPage }} 页</span><button :disabled="busy || !requestNext" @click="requestPage++; work.refresh()">下一页</button></nav>
    <template v-if="project?.can_manage_members || project?.can_manage_libraries">
      <h3>知识库治理</h3>
      <p>新建项目共用库先保存为草稿。知识库启用后，文件仍须独立审核发布。</p>
      <form v-if="project.can_manage_members" @submit.prevent="work.createLibrary"><fieldset :disabled="busy">
        <legend>创建项目共用库</legend>
        <label>知识库名称<input v-model="libraryDraft.name" maxlength="200" required></label>
        <label>安全标签<select v-model.number="libraryDraft.security_level" aria-label="安全标签"><option :value="0">公开</option><option :value="1">内部</option><option :value="2">受限</option><option :value="3">严格受限</option></select></label>
        <label>创建原因<textarea v-model="libraryDraft.reason" maxlength="500" required></textarea></label>
        <button type="submit">创建草稿知识库</button>
      </fieldset></form>
      <article v-for="row in libraries" :key="row.id">
        <strong>{{ row.name }} · #{{ row.id }}</strong>
        <p>{{ row.published ? '已启用' : '草稿' }} · 等级 {{ row.security_level }} · {{ { project: '项目共用', organization: '组织共用', restricted: '项目受限' }[row.access_scope as string] || row.access_scope }}</p>
        <button :disabled="busy" @click="work.editLibrary(row)">修改知识库设置</button>
        <button :disabled="busy" @click="work.selectLibrary(row)">管理库内授权</button>
      </article>
      <nav aria-label="知识库治理分页"><button :disabled="busy || libraryPage === 1" @click="libraryPage--; work.loadLibraries()">上一页</button><span>第 {{ libraryPage }} 页</span><button :disabled="busy || !libraryNext" @click="libraryPage++; work.loadLibraries()">下一页</button></nav>
      <form v-if="libraryEdit" @submit.prevent="work.saveLibrary"><fieldset :disabled="busy">
        <legend>修改知识库 #{{ libraryEdit.id }}</legend>
        <label v-if="libraryEdit.can_manage">知识库名称<input v-model="libraryEdit.name" maxlength="200" required></label>
        <label v-if="libraryEdit.can_manage"><input v-model="libraryEdit.published" type="checkbox">启用知识库读取</label>
        <template v-if="libraryEdit.can_manage_acl">
          <label>安全标签<select v-model.number="libraryEdit.security_level" aria-label="安全标签"><option :value="0">公开</option><option :value="1">内部</option><option :value="2">受限</option><option :value="3">严格受限</option></select></label>
          <label>共享范围<select v-model="libraryEdit.access_scope" aria-label="共享范围"><option value="project">项目共用</option><option value="restricted">项目受限</option><option value="organization">组织共用</option></select></label>
          <p>改为项目受限前须准备显式授权；组织共用需要组织安全管理权限。</p>
        </template>
        <label>修改原因<textarea v-model="libraryEdit.reason" maxlength="500" required></textarea></label>
        <button type="submit">保存知识库设置</button>
      </fieldset></form>
      <section v-if="selectedLibrary" aria-label="知识库独立授权">
        <h3>{{ selectedLibrary.name }} · 库内独立授权</h3>
        <p>项目受限库需要显式授权。保存会替换该用户在此库的全部动作和期限；下载、导出还需要查询权限。撤销原因使用上方的“审批或撤销说明”。</p>
        <article v-for="row in libraryMembers" :key="row.subject_id">
          <strong>{{ row.username }} · #{{ row.subject_id }}</strong>
          <p>{{ accessRoles[row.role] }} · {{ row.denied ? '已撤销' : '显式授权记录' }} · 等级 {{ row.clearance }} · 到期：{{ row.expires_at ? new Date(row.expires_at).toLocaleString() : '长期' }}</p>
          <p>{{ row.actions.map((action: string) => accessActions[action]).join('、') || '无库内动作权限' }}</p>
          <ul v-if="row.scoped_actions && !row.denied"><li v-for="grant in row.action_grants" :key="grant.action">{{ accessActions[grant.action] }} · 等级 {{ grant.clearance }} · {{ grant.expires_at ? new Date(grant.expires_at).toLocaleString() : '长期' }}</li></ul>
          <button v-if="row.can_manage" :disabled="busy" @click="work.editLibraryMember(row)">修改库内权限</button>
          <button v-if="row.can_manage && !row.denied" :disabled="busy" @click="work.revokeLibraryMember(row)">撤销库内权限</button>
        </article>
        <p v-if="!libraryMembers.length && !busy">暂无显式授权记录。</p>
        <nav aria-label="库内授权分页"><button :disabled="busy || libraryMemberPage === 1" @click="libraryMemberPage--; work.loadLibraryMembers()">上一页</button><span>第 {{ libraryMemberPage }} 页</span><button :disabled="busy || !libraryMemberNext" @click="libraryMemberPage++; work.loadLibraryMembers()">下一页</button></nav>
        <form @submit.prevent="work.saveLibraryMember"><fieldset :disabled="busy || !work.libraryMemberPolicy.value.library">
          <legend>设置库内独立授权</legend>
          <label>成员用户编号<input v-model.number="libraryMember.subject_id" type="number" min="1" required></label>
          <label>角色<select v-model="libraryMember.role" aria-label="角色" @change="libraryMember.actions = []"><option v-for="(label, role) in accessRoles" :key="role" :value="role">{{ label }}</option></select></label>
          <fieldset><legend>允许的动作</legend><label v-for="action in roleActions[libraryMember.role]" :key="action"><input v-model="libraryMember.actions" type="checkbox" :value="action">{{ accessActions[action] }}</label></fieldset>
          <label>权限等级<select v-model.number="libraryMember.clearance" aria-label="权限等级"><option :value="0">公开</option><option :value="1">内部</option><option :value="2">受限</option><option :value="3">严格受限</option></select></label>
          <label>到期时间（留空为长期）<input v-model="libraryMember.expires_at" type="datetime-local"></label>
          <label>授权原因<textarea v-model="libraryMember.reason" maxlength="500" required></textarea></label>
          <button type="submit">保存库内授权</button>
          <button type="button" @click="work.newLibraryMember">清空库内授权表单</button>
        </fieldset></form>
      </section>
    </template>
    <template v-if="project?.can_manage_members">
      <h3>项目成员</h3>
      <article v-for="row in members" :key="row.subject_id"><strong>{{ row.username }} · #{{ row.subject_id }}</strong>
        <p>{{ accessRoles[row.role] }} · {{ row.denied ? '已撤销' : '成员记录' }} · 到期：{{ row.expires_at ? new Date(row.expires_at).toLocaleString() : '长期' }}</p>
        <p>{{ row.actions.map((action: string) => accessActions[action]).join('、') || '无项目动作权限' }}</p>
        <ul v-if="row.scoped_actions"><li v-for="grant in row.action_grants" :key="grant.action">{{ accessActions[grant.action] }} · 等级 {{ grant.clearance }} · {{ grant.expires_at ? new Date(grant.expires_at).toLocaleString() : '长期' }}</li></ul>
        <button v-if="row.can_manage" :disabled="busy" @click="work.editMember(row)">修改权限</button>
        <button v-if="row.can_manage && !row.denied" :disabled="busy" @click="work.revoke(row)">撤销成员权限</button>
      </article>
      <nav aria-label="项目成员分页"><button :disabled="busy || memberPage === 1" @click="memberPage--; work.loadMembers()">上一页</button><span>第 {{ memberPage }} 页</span><button :disabled="busy || !memberNext" @click="memberPage++; work.loadMembers()">下一页</button></nav>
      <form @submit.prevent="work.saveMember"><h3>设置成员权限</h3><p>保存将用以下动作和统一期限替换该成员的项目授权。不能修改自己的权限。</p>
        <fieldset :disabled="busy || !work.policyVersion.value">
          <label>成员用户编号<input v-model.number="member.subject_id" type="number" min="1" required></label>
          <label>角色<select v-model="member.role" @change="member.actions = []"><option v-for="(label, role) in accessRoles" :key="role" :value="role">{{ label }}</option></select></label>
          <fieldset><legend>允许的动作</legend><label v-for="action in roleActions[member.role]" :key="action"><input v-model="member.actions" type="checkbox" :value="action">{{ accessActions[action] }}</label></fieldset>
          <label>权限等级<select v-model.number="member.clearance"><option :value="0">公开</option><option :value="1">内部</option><option :value="2">受限</option><option :value="3">严格受限</option></select></label>
          <label>到期时间（留空为长期）<input v-model="member.expires_at" type="datetime-local"></label>
          <label>修改原因<textarea v-model="member.reason" maxlength="500" required></textarea></label>
          <button type="submit">保存成员权限</button>
        </fieldset>
      </form>
    </template>
  </section>
</template>

<style scoped>
.project-access { display: grid; gap: 16px; }
.project-access label { display: grid; gap: 6px; }
.project-access form > fieldset { display: grid; gap: 12px; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); }
.project-access fieldset { min-width: 0; border: 0; padding: 0; }
.project-access input, .project-access select, .project-access textarea { max-width: 100%; box-sizing: border-box; }
.project-access nav { display: flex; gap: 12px; align-items: center; }
.project-access article { border-bottom: 1px solid var(--border-color, var(--mra-border)); padding-bottom: 12px; overflow-wrap: anywhere; }
</style>
