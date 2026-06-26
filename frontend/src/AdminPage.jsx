import { useEffect, useState } from 'react';
import './AdminPage.css';
import { API_BASE_URL, apiFetch } from './lib/api';

const SAMPLE_PRODUCTS = [
  {
    productCode: 'GDU0003',
    name: 'Nồi cơm cao tần Toshiba RC-10IX1PV 1 lít',
    imageUrl: 'http://127.0.0.1:8000/static/products/GDU0003.jpeg',
    quantity: 22,
    status: 'Còn hàng',
    description: 'Nồi cơm cao tần Toshiba cho gia đình nhỏ, có hẹn giờ 24 tiếng.',
    price: 2490000,
    discountPercent: 17,
    finalPrice: 2066700,
    brand: 'Toshiba',
    warranty: '12 tháng',
    productUrl: 'https://meta.vn/toshiba-rc-10ix1pv',
  },
];

export default function AdminPage({ onBack }) {
  const [health, setHealth] = useState(null);
  const [productsJson, setProductsJson] = useState(JSON.stringify(SAMPLE_PRODUCTS, null, 2));
  const [source, setSource] = useState('frontend_admin');
  const [isLoading, setIsLoading] = useState(false);
  const [message, setMessage] = useState('');

  const fetchHealth = async () => {
    try {
      const response = await apiFetch('/health');
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      setHealth(await response.json());
    } catch (error) {
      setHealth({ status: 'error', message: error.message });
    }
  };

  useEffect(() => {
    fetchHealth();
  }, []);

  const handleSyncProducts = async () => {
    setIsLoading(true);
    setMessage('');

    try {
      const products = JSON.parse(productsJson);
      if (!Array.isArray(products)) {
        throw new Error('Products JSON must be an array.');
      }

      const response = await apiFetch('/v1/kb/products/sync', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source: source.trim() || 'frontend_admin',
          syncMode: 'full',
          products,
        }),
      });
      const payload = await response.json();
      if (!response.ok || !payload.success) {
        throw new Error(payload?.error?.message || 'Product sync failed.');
      }

      setMessage(
        `Sync complete: received ${payload.data.received}, indexed ${payload.data.indexed}, failed ${payload.data.failed}.`
      );
    } catch (error) {
      setMessage(`Error: ${error.message}`);
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="admin-container">
      <header className="admin-header">
        <div className="admin-header-content">
          <h1>Admin: Product KB</h1>
          <button className="back-button" onClick={onBack}>Back to Chat</button>
        </div>
      </header>

      <main className="admin-content">
        <section className="add-document-section">
          <h2>Backend Connection</h2>
          <div className="connection-grid">
            <div>
              <div className="connection-label">API base URL</div>
              <code>{API_BASE_URL}</code>
            </div>
            <div>
              <div className="connection-label">Health</div>
              <span className={`health-pill ${health?.status === 'ok' ? 'ok' : 'error'}`}>
                {health?.status || 'checking'}
              </span>
            </div>
          </div>
          {health?.message && <p className="admin-help-text">{health.message}</p>}
          <button className="submit-button secondary-button" onClick={fetchHealth}>
            Refresh Health
          </button>
        </section>

        <section className="add-document-section">
          <h2>Sync Products</h2>
          <div className="form-group">
            <label htmlFor="source">Source</label>
            <input
              id="source"
              type="text"
              value={source}
              onChange={(event) => setSource(event.target.value)}
              disabled={isLoading}
            />
          </div>
          <div className="form-group">
            <label htmlFor="products-json">Products JSON Array</label>
            <textarea
              id="products-json"
              value={productsJson}
              onChange={(event) => setProductsJson(event.target.value)}
              rows="16"
              disabled={isLoading}
            />
          </div>
          <button className="submit-button" onClick={handleSyncProducts} disabled={isLoading}>
            {isLoading ? 'Syncing...' : 'Sync Product KB'}
          </button>
          {message && (
            <div className={`message ${message.startsWith('Error') ? 'error' : 'success'}`}>
              {message}
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
