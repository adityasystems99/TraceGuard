import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { loadRuntimeConfig, setConfig } from './config'

// read /config.json first (it never throws: a missing file means the build-time defaults)
loadRuntimeConfig().then((cfg) => {
  setConfig(cfg)
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  )
})
