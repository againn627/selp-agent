import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './styles/variables.css'
import './styles/global.css'
import './styles/titlebar.css'
import './styles/sidebar.css'
import './styles/chat.css'
import './styles/input.css'
import './styles/dialog.css'
import './styles/settings.css'
import './styles/workspacePanel.css'
import './styles/memoryActivity.css'
import './styles/sessionSwitcher.css'
import './styles/search.css'
import './styles/background.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
