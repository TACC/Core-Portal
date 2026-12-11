"""Settings exposed to templates as `{{ settings.* }}`, shared by settings.py and unit_test_settings.py."""

SETTINGS_EXPORT = [
    "PORTAL_ICON_FILENAME",
    "PORTAL_CSS_FILENAMES",
    "DEBUG",
    "GOOGLE_ANALYTICS_PROPERTY_ID",
    "PORTAL_NAMESPACE",
    "WORKBENCH_SETTINGS",
    "DOCS_CHATBOT_URL",
    "PORTAL_USER_ACCOUNT_SETUP_STEPS",
    "PORTAL_NOINDEX_APP_SHELL",
]
