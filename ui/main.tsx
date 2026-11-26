import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import MirrorPreviewWindow from './components/MirrorPreviewWindow';
import { initializeTheme } from './theme';
import './styles.css';
import './styles-ios.css';
import './styles-dark.css';
import './float-window.css';

initializeTheme();
const mirrorView = new URLSearchParams(location.search).get('view') === 'mirror';
document.documentElement.classList.toggle('mirror-view', mirrorView);
ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode>{mirrorView ? <MirrorPreviewWindow /> : <App />}</React.StrictMode>);
