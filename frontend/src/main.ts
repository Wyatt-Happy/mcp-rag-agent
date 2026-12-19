import { createApp } from 'vue'
import App from './App.vue'
import './style.css'
import 'katex/dist/katex.min.css'
import './workspace.css'
import { cardTilt } from './ui/motionDirectives'

if (import.meta.env.MODE === 'demo') {
  const { installDemoMode } = await import('./demo/installDemoMode')
  installDemoMode()
}

function updatePageVisibility() {
  document.documentElement.dataset.mraPageHidden = String(document.hidden)
}
document.addEventListener('visibilitychange', updatePageVisibility)
updatePageVisibility()

const app = createApp(App)
app.directive('card-tilt', cardTilt)
app.mount('#app')
