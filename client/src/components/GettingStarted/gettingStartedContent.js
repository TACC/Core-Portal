/**
 * Content for the Getting Started page.
 *
 * Each section may include a `videos` array. Add entries like
 *   { title: 'Uploading data', url: 'https://...' }
 * and a "Tutorial videos" block will appear in that section automatically.
 */

export const ACCOUNT_URL = 'https://accounts.tacc.utexas.edu/';

export const SECTIONS = [
  {
    id: 'before-you-begin',
    title: 'Before You Begin',
    videos: [],
  },
  { id: 'quick-start', title: 'Quick Start', videos: [] },
  { id: 'dashboard', title: 'Dashboard', videos: [] },
  { id: 'data-files', title: 'Data Files', videos: [] },
  { id: 'applications', title: 'Applications', videos: [] },
  { id: 'allocations', title: 'Allocations', videos: [] },
  { id: 'history', title: 'Job History', videos: [] },
  { id: 'system-status', title: 'System Status', videos: [] },
  { id: 'managing-your-account', title: 'Managing Your Account', videos: [] },
  { id: 'troubleshooting', title: 'Troubleshooting and Support', videos: [] },
];

export const DATA_AREAS = [
  [
    'My Data',
    'Private workspace for personal, pre-publication data. Provides read and write access.',
  ],
  [
    'My Projects',
    'Restricted workspaces for authorized project members, intended for pre-publication data.',
  ],
  ['Community Data', 'Public shared workspace. Generally read-only.'],
];

export const APPLICATION_EXAMPLES = [
  [
    'ADCIRC, OpenFOAM, OpenSees, QGIS, MATLAB',
    'Examples of project or portal applications. Availability varies.',
  ],
  [
    'Jupyter',
    'Interactive environment for code, equations, visualizations, and narrative text.',
  ],
  [
    'Compress Folder / Extract Files',
    'Basic file utilities for compressing and extracting files.',
  ],
  [
    'ParaView',
    'Data analysis and visualization, including work with very large datasets.',
  ],
];

export const TROUBLESHOOTING = [
  [
    'Cannot sign in',
    'Confirm that your TACC account is active and MFA is configured. Verify that you have access to this portal.',
  ],
  [
    'Cannot see a project or data area',
    'Confirm that you have been granted the appropriate project permissions.',
  ],
  [
    'Cannot modify a file',
    'Verify that you have write permission in the selected data area.',
  ],
  [
    'Cannot find an application',
    'Application availability is configured by portal and project. Contact your project or portal support team.',
  ],
  [
    'Cannot submit a job',
    'Verify that you have the required allocation and that the job input form is complete.',
  ],
  [
    'Need help with application settings',
    'Consult the application or project-specific instructions provided by your PI or project team.',
  ],
];
