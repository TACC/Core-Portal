import React, { useEffect, useState } from 'react';
import PropTypes from 'prop-types';
import { useNavigate, useLocation } from 'react-router-dom';
import queryString from 'query-string';
import { Button, DropdownSelector } from '_common';
import { useSystemDisplayName } from 'hooks/datafiles';
import styles from './Searchbar.module.scss';

const Searchbar = ({
  api,
  scheme = '',
  system = '',
  path = '',
  resultCount = 0,
  dataType = '',
  filterTypes,
  infiniteScroll = true,
  forbidWhitespace,
  className = '',
  siteSearch = false,
  sectionName,
  disabled = false,
  onSearchTipsClick = () => {},
}) => {
  const urlQueryParam = queryString.parse(window.location.search).query_string;
  const [query, setQuery] = useState(urlQueryParam);
  const navigate = useNavigate();
  const location = useLocation();
  const { query_string: hasQuery, filter: filterType } = queryString.parse(
    location.search
  );

  const systemDisplayName = useSystemDisplayName({ system, scheme, path });
  const displayName = sectionName || systemDisplayName;

  const allFilterTypesValue = `All ${dataType ? dataType : ''} Types`;

  const applyFilter = (newFilter) => {
    const prevQuery = queryString.parse(location.search);
    const updatedQuery = queryString.stringify({
      ...prevQuery,
      filter: newFilter || undefined,
      page: !infiniteScroll ? 1 : undefined,
    });
    navigate(`${location.pathname}?${updatedQuery}`);
  };

  const routeSearch = () => {
    const prevQuery = queryString.parse(location.search);
    const updatedQuery = queryString.stringify({
      ...prevQuery,
      query_string: query?.trim() || undefined,
      page: !infiniteScroll ? 1 : undefined,
    });
    navigate(`${location.pathname}?${updatedQuery}`);

    if (siteSearch) window.dispatchEvent(new Event('portal.search'));
  };

  // Reset form field on route change
  useEffect(() => {
    !hasQuery && !siteSearch && setQuery('');
  }, [hasQuery, location, siteSearch]);

  const onSubmit = (e) => {
    routeSearch();
    e.preventDefault();
  };

  const onClear = (e) => {
    e.preventDefault();
    if (filterType && filterType !== allFilterTypesValue) {
      applyFilter(undefined);
    }
    setQuery('');
    navigate(location.pathname);
  };

  const getValidationMessage = (value) => {
    if (/\s/.test(value) && forbidWhitespace)
      return 'Search term must be a single word with no spaces.';
    if (value.length < 3)
      return 'Include at least 3 characters in your search.';
    return '';
  };

  const onInput = (e) =>
    e.target.setCustomValidity(getValidationMessage(e.target.value));
  const onInvalid = (e) =>
    e.target.setCustomValidity(getValidationMessage(e.target.value));

  const onChange = (e) => setQuery(e.target.value);

  const showClear =
    (hasQuery && !siteSearch) ||
    (filterType && filterType !== allFilterTypesValue && filterTypes);
  const showSearchTips = dataType === 'Jobs';

  return (
    <form
      aria-label={`${displayName} Search`}
      className={`${className} ${styles['container']}`}
      onSubmit={onSubmit}
    >
      <div className={`input-group ${styles['query-fieldset']}`}>
        <div className="input-group-prepend">
          <Button
            attr="submit"
            type="secondary"
            disabled={disabled}
            size="medium"
            iconNameBefore="search"
          >
            Search
          </Button>
        </div>
        <input
          type="search"
          minLength="3"
          onInput={onInput}
          onInvalid={onInvalid}
          onChange={onChange}
          value={query || ''}
          name="query"
          aria-label={`Search ${displayName}`}
          className={`form-control ${styles['input']}`}
          placeholder={`Search ${displayName}`}
          data-testid="input"
          autoComplete="off"
          disabled={disabled}
        />
      </div>

      {filterTypes && filterTypes.length > 0 && api === 'tapis' && (
        <div className={styles['file-filter']}>
          <span>Filter:</span>
          <DropdownSelector
            onChange={(e) => applyFilter(e.target.value)}
            value={filterType ?? ''}
            disabled={disabled}
          >
            <option value="">{allFilterTypesValue}</option>
            {filterTypes.map((item) => (
              <option key={`fileTypeFilter${item}`}>{item}</option>
            ))}
          </DropdownSelector>
        </div>
      )}
      {((hasQuery && !siteSearch) ||
        (filterType && filterType !== allFilterTypesValue)) && (
        <div
          aria-label="Summary of Search Results"
          className={`${styles.results} ${disabled ? styles.hidden : ''}`}
          data-testid="summary-of-search-results"
        >
          {resultCount} results in {displayName || dataType}
        </div>
      )}
      {showClear && (
        <Button
          attr="reset"
          type="link"
          onClick={onClear}
          dataTestid="clear-button"
        >
          {`Back to All ${dataType ? dataType : 'Results'}`}
        </Button>
      )}
      {showClear && showSearchTips && (
        <span className={styles['separator']} aria-hidden="true">
          {' | '}
        </span>
      )}
      {showSearchTips && (
        <Button attr="button" type="link" onClick={onSearchTipsClick}>
          Search Tips
        </Button>
      )}
    </form>
  );
};

Searchbar.propTypes = {
  /* API endpoint values */
  api: PropTypes.string.isRequired,
  scheme: PropTypes.string.isRequired,
  system: PropTypes.string.isRequired,
  path: PropTypes.string.isRequired,
  resultCount: PropTypes.number,
  filterTypes: PropTypes.arrayOf(PropTypes.string),
  infiniteScroll: PropTypes.bool,
  forbidWhitespace: PropTypes.bool,
  dataType: PropTypes.string.isRequired,
  sectionName: PropTypes.string,
  /** Additional className(s) for the root element */
  className: PropTypes.string,
  siteSearch: PropTypes.bool,
  disabled: PropTypes.bool,
  onSearchTipsClick: PropTypes.func,
};

export default Searchbar;
