<script setup>
defineProps({sessions:Array,selected:String,loading:Boolean,error:String,disabled:Boolean})
defineEmits(['create','select'])
</script>

<template>
  <section class="session-panel" aria-label="聊天会话">
    <div class="session-heading"><h2>会话</h2><button type="button" class="secondary-button" :disabled="loading || disabled" @click="$emit('create')">＋ 新建会话</button></div>
    <p v-if="error" class="error">{{ error }}</p>
    <div class="session-list">
      <button v-for="session in sessions" :key="session.session_id" type="button" class="session-item" :class="{ selected:session.session_id===selected }" :aria-current="session.session_id===selected ? 'true':undefined" :disabled="loading || disabled" @click="$emit('select',session.session_id)">
        <span>{{ session.title || '新会话' }}</span><code>{{ session.session_id }}</code>
      </button>
      <p v-if="!sessions?.length && !loading" class="empty">暂无会话</p>
    </div>
  </section>
</template>
