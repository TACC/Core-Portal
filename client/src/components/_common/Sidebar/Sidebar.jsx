import React from 'react';
import PropTypes from 'prop-types';
import { NavLink as RRNavLink } from 'react-router-dom';
import { Nav, NavItem } from 'reactstrap';
import Icon from '_common/Icon';
import styles from './Sidebar.module.css';
import emptyStringValidator from '_common/CommonUtils';

const SidebarItem = ({
  to,
  iconName,
  label,
  children = null,
  disabled = false,
  hidden = false,
  external = false,
}) => {
  const content = (
    <div
      className={`${disabled ? styles['disabled'] : ''} ${
        styles['content']
      } nav-content`}
    >
      {iconName && <Icon name={iconName} className={styles['icon']} />}
      <span className={styles['text']}>{label}</span>
      {children}
    </div>
  );

  return (
    <NavItem>
      {external ? (
        // A page outside the React app
        <a
          href={to}
          target="_blank"
          rel="noopener noreferrer"
          aria-disabled={disabled}
          className={`nav-link ${styles['link']}`}
        >
          {content}
        </a>
      ) : (
        <RRNavLink
          to={to}
          aria-disabled={disabled}
          className={({ isActive }) =>
            `nav-link ${styles['link']} ${
              isActive ? styles['link--active'] : ''
            }`
          }
        >
          {content}
        </RRNavLink>
      )}
    </NavItem>
  );
};

SidebarItem.propTypes = {
  to: PropTypes.string.isRequired,
  iconName: PropTypes.string.isRequired,
  label: emptyStringValidator,
  children: PropTypes.node,
  disabled: PropTypes.bool,
  hidden: PropTypes.bool,
  external: PropTypes.bool,
};

/**
 * Groups sidebar items by their category, returning an object where keys are categories and values are arrays of items.
 * Items with no category are grouped under an empty string key. For empty string categories, the category label is not rendered in the sidebar.
 *
 * @param {*} items - An array of sidebar item objects, each potentially containing a 'category' property.
 * @returns {Object} An object with category keys and arrays of sidebar items as values.
 */
const groupByCategory = (items) => {
  return items
    .filter((item) => !item.hidden)
    .reduce((groups, item) => {
      const category = item.category || '';
      if (!groups[category]) groups[category] = [];
      groups[category].push(item);
      return groups;
    }, {});
};

const Sidebar = ({
  sidebarItems,
  addItemsBefore = [],
  addItemsAfter = [],
  loading = false,
  isMain = false,
  compact = false,
}) => {
  const groupedItems = groupByCategory(sidebarItems);

  return (
    <Nav
      className={`nav-sidebar ${styles['root']} ${
        isMain ? styles['main'] : ''
      } ${compact ? styles['compact'] : ''}`}
      vertical
    >
      {!loading && addItemsBefore
        ? addItemsBefore.map(
            (item) =>
              !item.hidden && (
                <NavItem className={item.className} key={item.className}>
                  {item.children}
                </NavItem>
              )
          )
        : null}

      {!loading &&
        Object.entries(groupedItems).map(([category, items]) => (
          <React.Fragment key={category}>
            {/* Sidebar category label.
            - Categories with empty strings will not have a label rendered.
            - If there is only one category, regardless of value, it is not rendered.
            */}
            {category && Object.keys(groupedItems).length > 1 && (
              <NavItem className={styles['category-label']}>
                <span className={styles['category-text']}>{category}</span>
              </NavItem>
            )}
            {items.map((item) => (
              <SidebarItem
                to={item.to}
                iconName={item.iconName}
                disabled={item.disabled}
                external={item.external}
                label={item.label}
                key={item.label}
              >
                {item.children}
              </SidebarItem>
            ))}
          </React.Fragment>
        ))}

      {!loading && addItemsAfter
        ? addItemsAfter.map(
            (item) =>
              !item.hidden && (
                <NavItem className={item.className} key={item.className}>
                  {item.children}
                </NavItem>
              )
          )
        : null}
    </Nav>
  );
};

Sidebar.propTypes = {
  sidebarItems: PropTypes.arrayOf(PropTypes.object).isRequired,
  addItemsBefore: PropTypes.arrayOf(PropTypes.object),
  addItemsAfter: PropTypes.arrayOf(PropTypes.object),
  loading: PropTypes.bool,
  isMain: PropTypes.bool,
  compact: PropTypes.bool,
};

export default Sidebar;
