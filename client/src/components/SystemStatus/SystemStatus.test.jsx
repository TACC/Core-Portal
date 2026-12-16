import React from 'react';
import { Provider } from 'react-redux';
import { render, waitFor } from '@testing-library/react';
import configureStore from 'redux-mock-store';
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useNavigationType,
} from 'react-router-dom';
import { vi } from 'vitest';
import { useWorkbenchConfig } from '@tacc/core-hooks';
import SystemStatus from './SystemStatus';

import fetchMock from 'fetch-mock';

vi.mock('@tacc/core-hooks', async (importOriginal) => ({
  ...(await importOriginal()),
  useWorkbenchConfig: vi.fn(),
}));

const mockStore = configureStore();
const list = [
  {
    display_name: 'Lonestar',
    hostname: 'lonestar.tacc.utexas.edu',
    is_operational: false,
    jobs: { running: 1, queued: 1 },
    load_percentage: 100,
  },
  {
    display_name: 'Stampede',
    hostname: 'stampede.tacc.utexas.edu',
    is_operational: true,
    jobs: { running: 1, queued: 2 },
    load_percentage: 100,
  },
];

const queues = [
  {
    name: 'development',
    down: false,
    hidden: false,
    free: 95,
    running: 10,
    waiting: 0,
  },
  {
    name: 'large',
    down: false,
    hidden: false,
    free: 100,
    running: 10,
    waiting: 0,
  },
];

describe('System Status Page Layout', () => {
  it('renders queue information', async () => {
    const store = mockStore({
      systemMonitor: { list, loading: false, error: false },
    });

    fetchMock.mock(
      'http://localhost:3000/api/system-monitor/lonestar.tacc.utexas.edu',
      {
        status: 200,
        body: queues,
      }
    );

    const { getByText } = render(
      <Provider store={store}>
        <MemoryRouter
          initialEntries={['/workbench/system-status/lonestar.tacc.utexas.edu']}
        >
          <Routes>
            <Route
              path="/workbench/system-status/*"
              element={<SystemStatus />}
            />
          </Routes>
        </MemoryRouter>
      </Provider>
    );

    await waitFor(() => {
      expect(getByText('System Status / Lonestar'));
      expect(getByText('development')).toBeDefined();
    });

    fetchMock.restore();
  });

  it('renders error message when no queue is found', async () => {
    const store = mockStore({
      systemMonitor: { list, loading: false, error: false },
    });

    fetchMock.mock(
      'http://localhost:3000/api/system-monitor/lonestar.tacc.utexas.edu',
      {
        status: 200,
        body: [],
      }
    );

    const { getByText } = render(
      <Provider store={store}>
        <MemoryRouter
          initialEntries={['/workbench/system-status/lonestar.tacc.utexas.edu']}
        >
          <Routes>
            <Route
              path="/workbench/system-status/*"
              element={<SystemStatus />}
            />
          </Routes>
        </MemoryRouter>
      </Provider>
    );

    await waitFor(() => {
      expect(
        getByText('Unable to gather system queue information')
      ).toBeDefined();
    });

    fetchMock.restore();
  });
});

const LocationDisplay = () => {
  const { pathname } = useLocation();
  const navigationType = useNavigationType();
  return (
    <>
      <div data-testid="pathname">{pathname}</div>
      <div data-testid="navigation-type">{navigationType}</div>
    </>
  );
};

const renderAtRoot = ({ defaultSystem, systemList = list } = {}) => {
  useWorkbenchConfig.mockReturnValue({
    data: { config: { defaultSystem } },
  });
  const store = mockStore({
    systemMonitor: { list: systemList, loading: false, error: false },
  });

  return render(
    <Provider store={store}>
      <MemoryRouter initialEntries={['/workbench/system-status']}>
        <Routes>
          <Route path="/workbench/system-status/*" element={<SystemStatus />} />
        </Routes>
        <LocationDisplay />
      </MemoryRouter>
    </Provider>
  );
};

describe('System Status default system redirect', () => {
  let warn;

  beforeEach(() => {
    warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    fetchMock.mock('begin:http://localhost:3000/api/system-monitor/', {
      status: 200,
      body: queues,
    });
  });

  afterEach(() => {
    warn.mockRestore();
    fetchMock.restore();
  });

  const expectSystem = async (view, name, hostname) => {
    await waitFor(() => {
      expect(view.getByTestId('pathname').textContent).toBe(
        `/workbench/system-status/${hostname}`
      );
      expect(view.getByText(`System Status / ${name}`)).toBeDefined();
    });
  };

  it('redirects to the configured default system', async () => {
    const view = renderAtRoot({ defaultSystem: 'Stampede' });

    await expectSystem(view, 'Stampede', 'stampede.tacc.utexas.edu');
    expect(view.getByTestId('navigation-type').textContent).toBe('REPLACE');
    expect(warn).not.toHaveBeenCalledWith(
      expect.stringContaining('defaultSystem')
    );
  });

  it('uses the first system when no default is configured', async () => {
    const view = renderAtRoot();

    await expectSystem(view, 'Lonestar', 'lonestar.tacc.utexas.edu');
    expect(warn).not.toHaveBeenCalledWith(
      expect.stringContaining('defaultSystem')
    );
  });

  it('does not redirect while the system list is empty', () => {
    const view = renderAtRoot({ defaultSystem: 'Stampede', systemList: [] });

    expect(view.getByTestId('pathname').textContent).toBe(
      '/workbench/system-status'
    );
  });
});
