import type { PlopTypes } from '@turbo/gen';

export default function generator(plop: PlopTypes.NodePlopAPI): void {
  plop.setGenerator('package', {
    description: 'Create a new shared package',
    prompts: [
      {
        type: 'input',
        name: 'name',
        message: 'Package name (e.g., db):',
      },
    ],
    actions: [
      {
        type: 'addMany',
        destination: '{{turbo.paths.root}}/packages/{{name}}',
        base: 'templates/package',
        templateFiles: 'templates/package/**',
      },
    ],
  });
}
