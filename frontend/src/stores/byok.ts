import { reactive, computed } from 'vue'

/**
 * Ephemeral in-memory BYOK (Bring Your Own Key) store.
 * SECURITY: Never persisted to localStorage, sessionStorage, or cookies.
 * Cleared automatically on page reload or logout.
 */
export const byokState = reactive({
  apiKey: '',
  baseUrl: '',
  model: '',
})

export const isByokActive = computed(() => byokState.apiKey.trim().length > 0)

export function clearByok() {
  byokState.apiKey = ''
  byokState.baseUrl = ''
  byokState.model = ''
}
