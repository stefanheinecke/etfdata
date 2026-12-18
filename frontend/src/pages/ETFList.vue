<template>
  <div class="page">
    <div class="page-header">
      <h1 class="page-title">ETF Explorer</h1>
      <p class="page-subtitle">Multi-asset ETF catalog with equity-focused holdings analytics. Select ETFs to compare in Portfolio Exposure.</p>
    </div>
    <div v-if="!hasApiKey" class="cta-banner">
      <div class="cta-text">
        <strong>You need an API key to load ETF data.</strong>
        <span>It's free and takes 10 seconds.</span>
      </div>
      <button class="cta-btn" @click="showApiKeyModal = true">Get Free API Key</button>
    </div>
    <div class="card" style="margin-bottom:1.5rem">
      <div class="filters">
        <div>
          <label class="label">Search</label>
          <input class="input" v-model="search" placeholder="Fund name, ISIN, class name, currency…" />
        </div>
        <div>
          <label class="label">Provider</label>
          <select class="input" v-model="filterProvider">
            <option value="">All</option>
            <option v-for="p in filterOptions.providers" :key="p" :value="p">{{ p }}</option>
          </select>
        </div>
        <div>
          <label class="label" for="asset-class-filter">Asset class</label>
          <select id="asset-class-filter" class="input" v-model="filterAssetClass">
            <option value="">All asset classes</option>
            <option v-for="asset in filterOptions.assetClasses" :key="asset" :value="asset">{{ asset }}</option>
          </select>
        </div>
        <div>
          <label class="label">Domicile</label>
          <select class="input" v-model="filterDomicile">
            <option value="">All</option>
            <option v-for="d in filterOptions.domiciles" :key="d" :value="d">{{ d }}</option>
          </select>
        </div>
        <div>
          <label class="label">Share-class currency</label>
          <select class="input" v-model="filterCurrency">
            <option value="">All</option>
            <option v-for="c in filterOptions.currencies" :key="c" :value="c">{{ c }}</option>
          </select>
        </div>
        <div>
          <label class="label">Distribution policy</label>
          <select class="input" v-model="filterDividendPolicy">
            <option value="">All</option>
            <option v-for="d in filterOptions.dividendPolicies" :key="d" :value="d">{{ d }}</option>
          </select>
        </div>
        <div>
          <label class="label">Sort by</label>
          <div style="display:flex;gap:.35rem">
            <select class="input" v-model="sortKey" style="flex:1">
              <option value="name">Fund name</option>
              <option value="fund_size">Fund Size</option>
              <option value="domicile">Domicile</option>
              <option value="benchmark">Benchmark</option>
              <option value="provider">Provider</option>
            </select>
            <button class="btn btn-outline sort-dir-btn" @click="sortDir = sortDir === 'asc' ? 'desc' : 'asc'" :title="sortDir === 'asc' ? 'Ascending' : 'Descending'">
              {{ sortDir === 'asc' ? '↑' : '↓' }}
            </button>
          </div>
        </div>
        <div style="display:flex;align-items:flex-end;gap:.5rem">
          <button class="btn btn-primary" @click="loadETFs" :disabled="loading">
            <span v-if="loading" class="spinner" style="width:14px;height:14px;border-width:2px"></span>
            {{ loading ? 'Loading…' : 'Refresh' }}
          </button>
          <button class="btn btn-outline" @click="resetFilters" title="Clear filters">✕</button>
        </div>
      </div>
      <div v-if="filteredETFs.length !== explorerFunds.length" style="margin-top:.75rem;font-size:.8rem;color:var(--text-muted)">
        Showing {{ filteredETFs.length }} of {{ explorerFunds.length }} funds
      </div>
    </div>
    <div v-if="error" class="error-box" style="margin-bottom:1.5rem">{{ error }}</div>
    <div v-if="selectedETFs.length" class="selection-bar">
      <span role="status">{{ selectedETFs.length }} ETF{{ selectedETFs.length === 1 ? '' : 's' }} selected</span>
      <div class="selection-actions">
        <button class="btn btn-outline" @click="selectedIds = []">Clear selection</button>
        <button class="btn btn-primary" @click="useForPortfolio" :disabled="loading">Use for Portfolio Exposure</button>
      </div>
    </div>
    <div v-if="loading" class="loading"><div class="spinner"></div> Loading ETFs...</div>
    <div v-else-if="filteredETFs.length" class="etf-grid">
      <div v-for="fund in paginatedETFs" :key="fund.key" class="etf-card"
        :class="{ 'is-selected': selectedIds.includes(fund.key), 'is-disabled': !isEligible(fund) }"
        :title="isEligible(fund) ? '' : ineligibleReason(fund)"
        @click="isEligible(fund) && toggleETF(fund)">
        <label class="etf-selection" @click.stop>
          <input type="checkbox" v-model="selectedIds" :value="fund.key" :disabled="!isEligible(fund)"
            :aria-label="'Select ' + fund.name + ' for portfolio exposure'" />
          {{ !isEligible(fund) ? ineligibleReason(fund) : selectedIds.includes(fund.key) ? 'Selected' : 'Select for portfolio' }}
        </label>
        <div class="etf-card-top">
          <span v-if="fund.provider" class="badge">{{ fund.provider }}</span>
        </div>
        <h3 class="etf-name" @click.stop="navigateToDetail(fund.detailETF)" style="cursor:pointer" title="View ETF details">{{ fund.name }}</h3>
        <span class="badge">{{ fund.asset_class || 'Unknown' }}</span>
        <p v-if="!fund.equity_analytics_supported" class="analytics-availability">Equity holdings analysis unavailable for this asset class.</p>
        <div class="etf-meta">
          <span v-if="fund.domicile">{{ fund.domicile }}</span>
          <span v-if="fund.fund_currency">{{ fund.fund_currency }}</span>
          <span v-if="fund.fund_size" :title="'Fund size in source currency (' + (fund.fund_size_currency || fund.fund_currency || 'unknown') + ')'">{{ formatSize(fund.fund_size) }} {{ fund.fund_size_currency || fund.fund_currency }}</span>
          <span v-if="fund.fund_size_usd" title="Fund size in USD" style="color:var(--text-muted)">(≈ {{ formatSize(fund.fund_size_usd) }} USD)</span>
        </div>
        <div v-if="fund.replication_method" class="etf-replication">{{ fund.replication_method }}</div>
      </div>
    </div>
    <div v-if="!loading && filteredETFs.length" class="pagination">
      <button class="btn btn-outline" @click="currentPage--" :disabled="currentPage <= 1">‹ Prev</button>
      <span>Page {{ currentPage }} of {{ totalPages }} ({{ pageRangeLabel }})</span>
      <button class="btn btn-outline" @click="currentPage++" :disabled="currentPage >= totalPages">Next ›</button>
    </div>
    <div v-else-if="!loading && !error" class="empty-state">
      <div class="empty-icon">📭</div>
      <p>No ETFs found. Make sure your API key is configured and the database is seeded.</p>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, onUnmounted, inject } from 'vue'

const showApiKeyModal = inject('showApiKeyModal')
const navigateToPortfolio = inject('navigateToPortfolio')
const navigateToDetail = inject('navigateToDetail')
const hasApiKey = inject('hasAuth', ref(!!localStorage.getItem('api_key')))
import { etfService } from '../services/api.js'

const allETFs = ref([])
const selectedIds = ref([])
const selectedETFs = computed(() => explorerFunds.value
  .filter(fund => selectedIds.value.includes(fund.key))
  .map(fund => fund.portfolioETF))
const loading = ref(false)
const error = ref('')
function handleStorage(event) {
  if (event.key === 'api_key' && event.newValue) loadETFs()
}

// Filters
const search = ref('')
const filterProvider = ref('')
const filterAssetClass = ref('')
const filterDomicile = ref('')
const filterCurrency = ref('')
const filterDividendPolicy = ref('')

// Sort — defaults to constituent count so the most-covered ETFs surface first.
const sortKey = ref('fund_size')
const sortDir = ref('desc')

// Pagination (client-side, over the full fetched + filtered set)
const currentPage = ref(1)
const pageSize = 60

const explorerFunds = computed(() => {
  const grouped = new Map()
  for (const etf of allETFs.value) {
    const key = etf.fund_id || `identity:${etf.id}`
    if (!grouped.has(key)) grouped.set(key, [])
    grouped.get(key).push(etf)
  }

  return [...grouped].map(([key, classes]) => {
    classes.sort((a, b) => String(a.isin || '').localeCompare(String(b.isin || '')))
    const portfolioETF = classes.find(isEligible) || classes[0]
    const fundData = classes.find(item => item.fund_name) || portfolioETF
    return {
      key,
      classes,
      portfolioETF,
      detailETF: portfolioETF,
      name: fundData.fund_name || 'Fund name unavailable',
      provider: fundData.provider,
      asset_class: fundData.asset_class,
      equity_analytics_supported: classes.some(item => item.equity_analytics_supported),
      domicile: fundData.domicile,
      fund_currency: fundData.fund_currency,
      fund_size: fundData.fund_size,
      fund_size_currency: fundData.fund_size_currency,
      fund_size_usd: fundData.fund_size_usd,
      replication_method: fundData.replication_method,
      benchmark: fundData.benchmark,
    }
  })
})

// Derive unique filter option lists from loaded data
const filterOptions = computed(() => {
  const uniq = (arr) => [...new Set(arr.filter(Boolean))].sort()
  return {
    providers:        uniq(allETFs.value.map(e => e.provider)),
    assetClasses:     uniq(allETFs.value.map(e => e.asset_class || 'Unknown')),
    domiciles:        uniq(allETFs.value.map(e => e.domicile)),
    currencies:       uniq(allETFs.value.map(e => e.currency)),
    dividendPolicies: uniq(allETFs.value.map(e => e.dividend_policy)),
  }
})

const filteredETFs = computed(() => {
  let list = explorerFunds.value

  const q = search.value.trim().toLowerCase()
  if (q) list = list.filter(fund => [
    fund.name, fund.provider, fund.asset_class, fund.domicile, fund.fund_currency,
    fund.benchmark, fund.replication_method,
    ...fund.classes.flatMap(item => [
      item.isin, item.name, item.currency, item.ter, item.dividend_policy,
      item.hedged == null ? null : item.hedged ? 'hedged' : 'unhedged', item.wkn,
    ]),
  ].some(value => value != null && String(value).toLowerCase().includes(q)))
  if (filterProvider.value)        list = list.filter(e => e.provider === filterProvider.value)
  if (filterAssetClass.value)      list = list.filter(e => (e.asset_class || 'Unknown') === filterAssetClass.value)
  if (filterDomicile.value)        list = list.filter(e => e.domicile === filterDomicile.value)
  if (filterCurrency.value)        list = list.filter(fund => fund.classes.some(item => item.currency === filterCurrency.value))
  if (filterDividendPolicy.value)  list = list.filter(fund => fund.classes.some(item => item.dividend_policy === filterDividendPolicy.value))

  const key = sortKey.value
  const dir = sortDir.value === 'asc' ? 1 : -1
  // Fund size varies by ETF currency, so sort on the USD-normalized value instead
  const getVal = (e) => {
    if (key === 'fund_size') return e.fund_size_usd ?? e.fund_size ?? ''
    return e[key] ?? ''
  }
  return [...list].sort((a, b) => {
    const av = getVal(a)
    const bv = getVal(b)
    if (typeof av === 'number' && typeof bv === 'number') return (av - bv) * dir
    return String(av).localeCompare(String(bv)) * dir
  })
})

const totalPages = computed(() => Math.max(1, Math.ceil(filteredETFs.value.length / pageSize)))
const paginatedETFs = computed(() => {
  const start = (currentPage.value - 1) * pageSize
  return filteredETFs.value.slice(start, start + pageSize)
})
const pageRangeLabel = computed(() => {
  if (!filteredETFs.value.length) return '0 of 0'
  const start = (currentPage.value - 1) * pageSize + 1
  const end = Math.min(start + pageSize - 1, filteredETFs.value.length)
  return `${start}–${end} of ${filteredETFs.value.length}`
})

// Jump back to page 1 whenever the filtered/sorted set changes shape
watch([search, filterProvider, filterAssetClass, filterDomicile, filterCurrency, filterDividendPolicy, sortKey, sortDir], () => {
  currentPage.value = 1
})

function resetFilters() {
  search.value = ''
  filterProvider.value = ''
  filterAssetClass.value = ''
  filterDomicile.value = ''
  filterCurrency.value = ''
  filterDividendPolicy.value = ''
  sortKey.value = 'fund_size'
  sortDir.value = 'desc'
  currentPage.value = 1
}

// Not selectable for Portfolio Exposure: equity analytics needs a supported
// asset class and at least one stored holding for the latest snapshot.
function isEligible(etf) {
  if (Array.isArray(etf.classes)) return etf.classes.some(isEligible)
  return !!etf.equity_analytics_supported && !!etf.holdings_count
}
function ineligibleReason(etf) {
  if (Array.isArray(etf.classes)) {
    if (!etf.equity_analytics_supported) return 'Not selectable — equity holdings analysis unavailable for this asset class.'
    return 'Not selectable — no constituents stored for any share class yet.'
  }
  if (!etf.equity_analytics_supported) return 'Not selectable — equity holdings analysis unavailable for this asset class.'
  return 'Not selectable — no constituents stored in the database yet.'
}

function formatSize(n) {
  if (n>=1e9) return (n/1e9).toFixed(1)+'B'
  if (n>=1e6) return (n/1e6).toFixed(0)+'M'
  return n.toLocaleString()
}

async function loadETFs() {
  loading.value=true; error.value=''
  try {
    const r = await etfService.getETFs(0, 5000)
    allETFs.value = r.data
    const eligibleIds = new Set(explorerFunds.value.filter(isEligible).map(fund => fund.key))
    selectedIds.value = selectedIds.value.filter(id => eligibleIds.has(id))
    currentPage.value = 1
  } catch(e) {
    error.value = e.response?.data?.detail || e.message
  } finally {
    loading.value = false
  }
}

function toggleETF(fund) {
  if (selectedIds.value.includes(fund.key)) {
    selectedIds.value = selectedIds.value.filter(selectedId => selectedId !== fund.key)
    return
  }
  if (!isEligible(fund)) return
  selectedIds.value = [...selectedIds.value, fund.key]
}

function useForPortfolio() {
  if (selectedETFs.value.length) navigateToPortfolio(selectedETFs.value)
}

onMounted(() => {
  window.addEventListener('storage', handleStorage)
  loadETFs()
})
onUnmounted(() => window.removeEventListener('storage', handleStorage))
</script>

<style scoped>
.filters{display:flex;gap:1rem;flex-wrap:wrap;align-items:flex-end}
.filters>div{flex:1;min-width:150px}
.sort-dir-btn{padding:.45rem .65rem;font-size:1rem;line-height:1;flex-shrink:0}
.etf-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:1rem}
.etf-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:1.25rem;cursor:pointer;transition:all .2s;box-shadow:var(--shadow)}
.etf-card:hover{border-color:#1a6ab8;box-shadow:var(--shadow-md);transform:translateY(-2px)}
.etf-card.is-disabled{opacity:.5;cursor:not-allowed;filter:grayscale(60%)}
.etf-card.is-disabled:hover{border-color:var(--border);box-shadow:var(--shadow);transform:none}
.etf-card.is-disabled .etf-selection{cursor:not-allowed}
.etf-card.is-disabled input[type=checkbox]{cursor:not-allowed}
.etf-card.is-selected{border-color:#0f4c81;box-shadow:0 0 0 2px rgba(15,76,129,.2)}
.etf-card:focus-within{outline:2px solid #1a6ab8;outline-offset:3px}
.etf-selection{display:flex;align-items:center;gap:.5rem;margin-bottom:.85rem;font-size:.8rem;color:var(--text-muted);cursor:pointer;width:fit-content}
.etf-selection input{width:17px;height:17px;accent-color:#0f4c81;cursor:pointer}
.selection-bar{display:flex;justify-content:space-between;align-items:center;gap:1rem;flex-wrap:wrap;margin-bottom:1rem;padding:1rem 1.25rem;background:var(--surface);border:1px solid var(--border);border-radius:var(--radius)}
.selection-bar>span{font-weight:600;color:var(--text)}
.selection-actions{display:flex;gap:.5rem;flex-wrap:wrap}
.etf-card-top{display:flex;justify-content:space-between;align-items:center;margin-bottom:.5rem}
.etf-ticker{font-size:1rem;font-weight:700;color:#0f4c81}
.etf-ter{font-size:.75rem;color:var(--text-muted);font-weight:500}
.etf-name{font-size:.95rem;font-weight:600;color:var(--text);margin-bottom:.25rem;line-height:1.3}
.analytics-availability{font-size:.75rem;color:var(--text-muted);margin:.4rem 0}
.etf-isin{font-size:.75rem;color:var(--text-muted);font-family:monospace;margin-bottom:.75rem}
.etf-meta{display:flex;gap:.75rem;font-size:.8rem;color:var(--text-muted);flex-wrap:wrap}
.etf-constituents{display:flex;justify-content:space-between;align-items:center;margin-top:.85rem;padding-top:.65rem;border-top:1px solid var(--border);font-size:.8rem;color:var(--text-muted)}
.etf-constituents strong{color:var(--text);font-variant-numeric:tabular-nums}
.etf-replication{margin-top:.5rem;font-size:.75rem;color:var(--text-muted)}
.pagination{display:flex;align-items:center;justify-content:center;gap:1rem;margin-top:1.5rem;font-size:.85rem;color:var(--text-muted)}
.badge-acc{background:rgba(0,201,167,.12);color:#009f86;border-radius:4px;padding:1px 6px;font-size:.7rem;font-weight:600}
.badge-dist{background:rgba(15,76,129,.1);color:#0f4c81;border-radius:4px;padding:1px 6px;font-size:.7rem;font-weight:600}
.cta-banner{display:flex;align-items:center;justify-content:space-between;gap:1rem;background:var(--surface);border:1.5px solid var(--border);border-radius:12px;padding:1rem 1.25rem;margin-bottom:1.5rem;flex-wrap:wrap;box-shadow:var(--shadow)}
.cta-text{display:flex;flex-direction:column;gap:.2rem;font-size:.9rem}
.cta-text strong{color:var(--text)}
.cta-text span{color:var(--text-muted)}
.cta-btn{padding:.55rem 1.2rem;background:#0f4c81;color:#fff;border:none;border-radius:8px;font-weight:700;font-size:.875rem;cursor:pointer;white-space:nowrap;flex-shrink:0}
.cta-btn:hover{background:#1a6ab8}
</style>
