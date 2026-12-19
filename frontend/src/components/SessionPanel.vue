<script setup>
import { formatTime } from '../resources.js'
import { ref } from 'vue'
defineProps({sessions:Array,selected:String,loading:Boolean,error:String,disabled:Boolean,deleteDisabled:Boolean})
const emit=defineEmits(['create','select','delete'])
const confirming=ref('')
function remove(id) { confirming.value='';emit('delete',id) }
</script>

<template>
  <nav class="session-panel" aria-label="会话管理">
    <div class="session-heading"><h2>会话</h2><button type="button" class="secondary-button" :disabled="loading || disabled" @click="$emit('create')">＋ 新建会话</button></div>
    <p v-if="error" class="error">{{ error }}</p>
    <div class="session-list">
      <div v-for="session in sessions" :key="session.session_id" class="session-row" :class="{ selected:session.session_id===selected }">
        <div class="session-row-main">
          <button type="button" class="session-item" :title="`创建时间：${formatTime(session.started_at)}\n最近活动：${formatTime(session.updated_at)}`" :aria-current="session.session_id===selected ? 'true':undefined" :disabled="loading || disabled" @click="$emit('select',session.session_id)">
            <span>{{ session.title || '新会话' }}</span><code>{{ session.label }}{{ session.started_at ? ' · ' + formatTime(session.started_at,true) : '' }}</code>
          </button>
          <button type="button" class="session-delete" :aria-label="`删除会话：${session.title || '新会话'}`" :disabled="loading || disabled || deleteDisabled" @click="confirming=session.session_id" title="删除会话">×</button>
        </div>
        <div v-if="confirming===session.session_id" class="session-confirm" role="group" aria-label="确认删除会话">
          <p>确认删除 {{ session.label }} 及其聊天记录吗？已生成的文件将保留。</p><button type="button" :disabled="loading || disabled || deleteDisabled" @click="remove(session.session_id)">确认删除</button><button type="button" @click="confirming=''">取消</button>
        </div>
      </div>
      <p v-if="!sessions?.length && !loading" class="empty">暂无会话</p>
    </div>
  </nav>
</template>
