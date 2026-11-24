<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { copyText } from '@/utils/clipboard'

const props = withDefaults(
  defineProps<{
    text: string
    label?: string
    tooltip?: string
    btnText?: string
    stopPropagation?: boolean
  }>(),
  {
    label: '',
    tooltip: '',
    btnText: '',
    stopPropagation: true,
  },
)

const copied = ref(false)
let resetTimer: number | null = null

const tipText = computed(() => {
  if (copied.value) return '已复制'
  if (props.tooltip) return props.tooltip
  return props.label ? `复制${props.label}` : '复制内容'
})

async function handleClick(ev: MouseEvent): Promise<void> {
  if (props.stopPropagation) {
    ev.stopPropagation()
  }
  const ok = await copyText(props.text, props.label || undefined)
  if (!ok) return
  copied.value = true
  if (resetTimer !== null) {
    window.clearTimeout(resetTimer)
  }
  resetTimer = window.setTimeout(() => {
    copied.value = false
    resetTimer = null
  }, 1500)
}

onBeforeUnmount(() => {
  if (resetTimer !== null) {
    window.clearTimeout(resetTimer)
    resetTimer = null
  }
})
</script>

<template>
  <el-tooltip :content="tipText" placement="top" :show-after="220">
    <button
      type="button"
      class="bg-copy-btn"
      :class="{ 'is-copied': copied, 'has-text': Boolean(props.btnText) }"
      :aria-label="tipText"
      @click="handleClick"
    >
      <svg
        v-if="!copied"
        class="bcb-svg"
        viewBox="0 0 16 16"
        width="13"
        height="13"
        fill="none"
        stroke="currentColor"
        stroke-width="1.4"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <rect x="5.5" y="5.5" width="8" height="8.5" rx="1.4" />
        <path d="M10.5 5.5V3.9A1.4 1.4 0 0 0 9.1 2.5H3.9A1.4 1.4 0 0 0 2.5 3.9v5.2a1.4 1.4 0 0 0 1.4 1.4h1.6" />
      </svg>
      <svg
        v-else
        class="bcb-svg"
        viewBox="0 0 16 16"
        width="13"
        height="13"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <path d="M3.2 8.4l3.1 3.1 6.5-6.8" />
      </svg>
      <span v-if="props.btnText" class="bcb-txt">{{ copied ? '已复制' : props.btnText }}</span>
    </button>
  </el-tooltip>
</template>

<style scoped>
.bg-copy-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 2px 5px;
  border-radius: 5px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--txt-muted, #64748b);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.2;
  cursor: pointer;
  flex-shrink: 0;
  transition: color 0.14s ease, background-color 0.14s ease, border-color 0.14s ease;
}

.bg-copy-btn.has-text {
  padding: 3px 8px;
  border-color: var(--border-line, #dce3ec);
  background: #ffffff;
}

.bg-copy-btn:hover {
  color: var(--brand, #1d4ed8);
  background: var(--brand-soft, #eff6ff);
  border-color: var(--brand-border, #bfdbfe);
}

.bg-copy-btn.is-copied {
  color: var(--sev-ok, #059669);
  background: var(--sev-ok-bg, #ecfdf5);
  border-color: var(--sev-ok-border, #a7f3d0);
}

.bcb-svg {
  display: block;
  flex-shrink: 0;
}

.bcb-txt {
  white-space: nowrap;
}
</style>
