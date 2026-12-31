import { createRoot } from 'react-dom/client'
import App from './App.tsx'
import './index.css'
import { prefetch } from './lib/queryClient'
import { API } from './config/api'

// Start the data requests now, in parallel with downloading the page code,
// instead of after the page component mounts.
prefetch(API.sensors);
if (!window.location.pathname.startsWith('/embed')) prefetch(API.hourly);

createRoot(document.getElementById("root")!).render(<App />);
