import React from 'react';
import { createMemoryHistory } from 'history';
import configureStore from 'redux-mock-store';
import { fireEvent, within } from '@testing-library/react';
import { vi } from 'vitest';
import renderComponent from 'utils/testing';
import { initialIntroMessageComponents as introMessageComponents } from '../../redux/reducers/portalMessages.reducers';
import GettingStarted from './index';
import {
  SECTIONS,
  DATA_AREAS,
  APPLICATION_EXAMPLES,
  TROUBLESHOOTING,
} from './gettingStartedContent';

const mockStore = configureStore();

function renderGettingStarted() {
  const history = createMemoryHistory({
    initialEntries: ['/workbench/getting-started'],
  });
  const store = mockStore({ introMessageComponents });
  return renderComponent(<GettingStarted />, store, history);
}

describe('GettingStarted', () => {
  it('should render the page header and introduction', () => {
    const { getByText } = renderGettingStarted();
    expect(getByText('Getting Started')).toBeDefined();
    expect(getByText(/About This Guide/)).toBeDefined();
    expect(getByText(/Who This Guide Is For/)).toBeDefined();
    expect(getByText(/How to Use This Guide/)).toBeDefined();
  });

  it('should render a table of contents with a link for every section', () => {
    const { getByRole } = renderGettingStarted();
    const toc = getByRole('navigation', { name: 'Guide contents' });
    const links = within(toc).getAllByRole('link');

    expect(links).toHaveLength(SECTIONS.length);
    SECTIONS.forEach(({ id, title }) => {
      expect(within(toc).getByText(title).closest('a')).toHaveAttribute(
        'href',
        `#${id}`
      );
    });
  });

  it('should render every section as an anchor target', () => {
    const { container } = renderGettingStarted();
    SECTIONS.forEach(({ id }) => {
      expect(container.querySelector(`section#${id}`)).not.toBeNull();
    });
  });

  it.each([
    ['Data Files data areas', DATA_AREAS],
    ['Applications examples', APPLICATION_EXAMPLES],
    ['Troubleshooting', TROUBLESHOOTING],
  ])('should render every row of the %s table', (_name, rows) => {
    const { getByRole } = renderGettingStarted();
    rows.forEach(([label]) => {
      expect(getByRole('cell', { name: label })).toBeDefined();
    });
  });

  it('should render three tables', () => {
    const { getAllByRole } = renderGettingStarted();
    expect(getAllByRole('table')).toHaveLength(3);
  });

  describe('tutorial videos', () => {
    const dataFiles = SECTIONS.find((section) => section.id === 'data-files');
    const originalVideos = dataFiles.videos;

    afterEach(() => {
      dataFiles.videos = originalVideos;
    });

    it('should not render any video block when no videos are configured', () => {
      const { queryByText } = renderGettingStarted();
      expect(queryByText('Tutorial videos')).toBeNull();
    });

    //TODO: Add videos
    // it('should render configured videos only in their own section', () => {
    //   dataFiles.videos = [
    //     { title: 'Uploading data', url: '' },
    //     { title: 'Searching for files', url: '' },
    //   ];
    //   const { container, getAllByText, getByText } = renderGettingStarted();

    //   expect(getAllByText('Tutorial videos')).toHaveLength(1);

    //   const section = within(container.querySelector('section#data-files'));
    //   expect(section.getByText('Tutorial videos')).toBeDefined();

    //   const upload = section.getByRole('link', { name: 'Uploading data' });
    //   expect(upload).toHaveAttribute('href', '');
    //   expect(upload).toHaveAttribute('target', '_blank');
    //   expect(upload.getAttribute('rel')).toContain('noopener');
    //   expect(
    //     section.getByRole('link', { name: 'Searching for files' })
    //   ).toHaveAttribute('href', '');

    //   const quickStart = within(container.querySelector('section#quick-start'));
    //   expect(quickStart.queryByText('Tutorial videos')).toBeNull();
    //   expect(getByText('Uploading data')).toBeDefined();
    // });
  });
});
