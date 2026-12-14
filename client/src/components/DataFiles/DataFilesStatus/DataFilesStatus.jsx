import { findSystemDisplayName, findProjectTitle } from 'utils/systems';
import truncateMiddle from 'utils/truncateMiddle';

const OPERATION_MAP = {
  mkdir: 'added',
  rename: 'renamed',
  upload: 'uploaded',
  move: 'moved',
  copy: 'copied',
  trash: 'moved',
  makepublic: 'copied',
  toastMap(operation, status, systemList, projectList, { response, copy_count }) {
    if (status !== 'SUCCESS') {
      switch (operation) {
        case 'mkdir':
          return 'Add folder failed';
        case 'makepublic':
          return 'Copy to Public Data failed';
        default:
          return `${
            operation.charAt(0).toUpperCase() + operation.slice(1)
          } failed`;
      }
    }

    /* Post-process mapped operation message to get a toast message translation. */
    const type = response.nativeFormat === 'dir' ? 'Folder' : 'File';
    const mappedOp = getOperationText(operation);
    switch (operation) {
      case 'trash':
        return `${type} ${mappedOp} to trash`;
      case 'Unknown':
        return `${type} received an unknown operation`;
      case 'rename':
        return `${type} ${mappedOp} to ${truncateMiddle(response.name, 20)}`;
      case 'mkdir':
        return `${response.name} ${mappedOp}`;
      case 'upload':
      case 'move':
      case 'copy': {
        const { path, systemId, source } = response;
        const destPath = path.split('/').slice(0, -1).join('/');
        const projectName = findProjectTitle(projectList, systemId);

        let op = mappedOp;

        if (mappedOp === 'copied') {
          const srcSystem =
            source.split('/')[0] === 'https:'
              ? source.split('/')[7]
              : source.split('/')[2];
          const destSystem = systemId;
          if (srcSystem !== destSystem) {
            op = 'started copying';
          }
        }

        let dest;

        if (projectName) {
          dest =
            destPath === '/' || destPath === '' ? `${projectName}/` : destPath;
        } else {
          dest =
            destPath === '/' || destPath === ''
              ? `${findSystemDisplayName(systemList, systemId)}/`
              : destPath;
        }

        const label =
          operation === 'copy' && copy_count > 1 ? `${copy_count} Files` : type;
        return `${label} ${op} to ${truncateMiddle(dest, 20)}`;
      }
      case 'makepublic':
        return `${type} ${mappedOp} to Public Data`;
      default:
        return `${mappedOp}`;
    }
  },
};

export function getOperationText(operation) {
  if (operation in OPERATION_MAP) {
    return OPERATION_MAP[operation];
  }
  return 'Unknown';
}

export default OPERATION_MAP;
