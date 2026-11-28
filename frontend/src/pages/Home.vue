<template>
  <section class="concept-shell">
    <iframe
      class="concept-frame"
      :srcdoc="brandedHtml"
      :title="`${BRAND.name} Frontpage`"
    ></iframe>
  </section>
</template>

<script setup>
import { computed } from 'vue'
import conceptHtml from '../../trueetf_concept.html?raw'
import { getApiBaseUrl } from '../services/apiBaseUrl.js'
import { BRAND } from '../brand.js'

// The marketing page is static HTML/JS rendered in an iframe.
const brandedHtml = computed(() => conceptHtml
  .replaceAll('https://api.trueetf.com', getApiBaseUrl()))
</script>

<style scoped>
.concept-shell {
  width: 100%;
  min-height: 100vh;
  background: #f8f9fb;
}

.concept-frame {
  width: 100%;
  height: 100vh;
  border: 0;
  display: block;
  background: #f8f9fb;
}
</style>
