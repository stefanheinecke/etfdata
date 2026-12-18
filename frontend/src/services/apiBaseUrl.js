import { BRAND } from '../brand.js'

const brandApiUrl = `https://api.${BRAND.domain}`
const knownCrossSiteApiHosts = new Set([
  'etfdata-production.up.railway.app',
  'api.trueetf.com',
])

export function getApiBaseUrl() {
  const normalizeUrl = value => {
    const url = value?.trim().replace(/\/+$/, '')
    if (!url) return ''
    const host = new URL(url, window.location.origin).hostname.toLowerCase()
    return knownCrossSiteApiHosts.has(host) ? brandApiUrl : url
  }

  return normalizeUrl(window.__ETF_RUNTIME_CONFIG__?.apiBaseUrl)
    || normalizeUrl(import.meta.env.VITE_API_URL)
    || brandApiUrl
}
