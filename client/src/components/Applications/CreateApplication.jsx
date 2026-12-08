import React, { useState } from 'react';
import { useDispatch } from 'react-redux';
import { Link } from 'react-router-dom';
import { Formik, Form } from 'formik';
import {
  Button as SubmitButton,
  Modal,
  ModalHeader,
  ModalBody,
  ModalFooter,
} from 'reactstrap';
import { Button, FormField } from '_common';
import { fetchUtil } from 'utils/fetchUtil';
import styles from './CreateApplication.module.scss';
import { APPLICATIONS, WORKBENCH } from '../../constants/routes';

const stepTitles = {
  overview: 'App Creation Overview',
  form: 'Create Application',
  confirmation: 'App Created',
};

const runtimeOptions = [
  ['DOCKER', 'DOCKER — container image for Docker systems'],
  ['SINGULARITY', 'SINGULARITY — Apptainer image, commonly used on HPC'],
  ['ZIP', 'ZIP — archive of scripts or binaries that run on the host'],
];

const executionFields = [
  ['execSystemExecDir', 'Working directory', 'Directory where the app starts.'],
  ['execSystemInputDir', 'Input directory', 'Where Tapis stages job inputs.'],
  [
    'execSystemOutputDir',
    'Output directory',
    'Where Tapis looks for job outputs.',
  ],
  [
    'execSystemLogicalQueue',
    'Logical queue',
    'Default scheduler queue for batch jobs.',
  ],
  ['nodeCount', 'Nodes', 'Number of compute nodes to request.', 'number'],
  [
    'coresPerNode',
    'Cores per node',
    'Number of CPU cores to request on each node.',
    'number',
  ],
  ['memoryMB', 'Memory (MB)', 'Memory to request per node.', 'number'],
  [
    'maxMinutes',
    'Maximum minutes',
    'Maximum time to request for a job.',
    'number',
  ],
  [
    'archiveSystemId',
    'Archive system',
    'System where Tapis archives job outputs.',
  ],
  [
    'archiveSystemDir',
    'Archive directory',
    'Destination relative to the archive system root. Required when an archive system is specified.',
  ],
  ['mpiCmd', 'MPI command', 'Launcher for MPI jobs, such as mpirun.'],
  [
    'cmdPrefix',
    'Command prefix',
    'Text prepended to the launch command. Leave empty when using MPI.',
  ],
];

const collections = [
  [
    'fileInputs',
    'File inputs',
    'JSON array of named files to stage. Use name, sourceUrl, and targetPath fields.',
  ],
  [
    'fileInputArrays',
    'File input arrays',
    'JSON array of named file groups. Each group uses sourceUrls and targetDir.',
  ],
  [
    'parameterSet',
    'Arguments and environment',
    'JSON object for appArgs, containerArgs, schedulerOptions, envVariables, and archiveFilter.',
  ],
];

const initialValues = {
  id: '',
  version: '1.0',
  description: '',
  containerImage: '',
  runtime: 'DOCKER',
  runtimeVersion: '',
  jobType: 'FORK',
  execSystemId: '',
  isMpi: false,
  locked: false,
  maxJobs: -1,
  maxJobsPerUser: -1,
  strictFileInputs: false,
  tags: '',
  ...Object.fromEntries(
    [...executionFields, ...collections].map(([name]) => [name, ''])
  ),
};

const AppField = ({ name, ...props }) => (
  <FormField id={`create-app-${name}`} name={name} {...props} />
);

const CreateApplication = () => {
  const [open, setOpen] = useState(false);
  const [step, setStep] = useState('overview');
  const [createdApp, setCreatedApp] = useState(null);
  const dispatch = useDispatch();
  const close = () => setOpen(false);

  const submit = async (values, { setStatus, setFieldError }) => {
    setStatus(undefined);
    const jobAttributes = {
      execSystemId: values.execSystemId.trim(),
      isMpi: values.isMpi,
    };
    for (const [name, , , type] of executionFields) {
      if (values[name] !== '') {
        jobAttributes[name] =
          type === 'number' ? Number(values[name]) : values[name].trim();
      }
    }
    for (const [name, label] of collections) {
      if (!values[name].trim()) continue;
      try {
        const parsed = JSON.parse(values[name]);
        const wantsObject = name === 'parameterSet';
        if (
          wantsObject
            ? !parsed || typeof parsed !== 'object' || Array.isArray(parsed)
            : !Array.isArray(parsed)
        ) {
          throw new Error();
        }
        jobAttributes[name] = parsed;
      } catch {
        setFieldError(
          name,
          `${label} must be a valid JSON ${name === 'parameterSet' ? 'object' : 'array'}.`
        );
        return;
      }
    }

    try {
      const app = await fetchUtil({
        url: '/api/workspace/apps/',
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          id: values.id.trim(),
          version: values.version.trim(),
          description: values.description.trim(),
          containerImage: values.containerImage.trim(),
          runtime: values.runtime,
          runtimeVersion: values.runtimeVersion.trim() || undefined,
          runtimeOptions:
            values.runtime === 'SINGULARITY' ? ['SINGULARITY_RUN'] : undefined,
          jobType: values.jobType,
          locked: values.locked,
          maxJobs: values.maxJobs === '' ? undefined : values.maxJobs,
          maxJobsPerUser:
            values.maxJobsPerUser === '' ? undefined : values.maxJobsPerUser,
          strictFileInputs: values.strictFileInputs,
          tags: values.tags
            .split(',')
            .map((tag) => tag.trim())
            .filter(Boolean),
          jobAttributes,
        }),
      });
      dispatch({ type: 'GET_APPS' });
      setCreatedApp(app);
      setStep('confirmation');
    } catch (error) {
      setStatus(error.message || 'Could not create the application.');
    }
  };

  return (
    <div>
      <Button
        onClick={() => {
          setStep('overview');
          setCreatedApp(null);
          setOpen(true);
        }}
      >
        + App
      </Button>
      {open && (
        <Formik initialValues={initialValues} onSubmit={submit}>
          {({ isSubmitting, status }) => (
            <Modal
              isOpen
              scrollable
              contentClassName={styles.content}
              labelledBy="create-application-title"
              toggle={isSubmitting ? undefined : close}
              keyboard={!isSubmitting}
              backdrop="static"
            >
              <ModalHeader
                id="create-application-title"
                toggle={isSubmitting ? undefined : close}
                charCode="&#xe912;"
              >
                {stepTitles[step]}
              </ModalHeader>
              <ModalBody key={step}>
                {step === 'form' && (
                  <Form id="create-application-form">
                    <AppField
                      name="id"
                      label="Application ID"
                      required
                      pattern="[A-Za-z0-9._~\\-]+"
                      maxLength={80}
                      description="A short application name unique within this tenant."
                    />
                    <AppField
                      name="version"
                      label="Version"
                      required
                      pattern="[A-Za-z0-9._~\\-]+"
                      maxLength={80}
                      description="Together with the ID, identifies this version. For example, 1.0.0."
                    />
                    <AppField
                      name="description"
                      label="Description"
                      type="textarea"
                      maxLength={2048}
                      description="Describe what the application does."
                    />
                    <AppField
                      name="containerImage"
                      label="Container image or archive"
                      required
                      maxLength={256}
                      description="Image reference for Docker or Singularity, or the path or URL of a ZIP payload."
                    />
                    <AppField
                      name="runtime"
                      label="Runtime"
                      type="select"
                      description="Choose a runtime supported by your execution system. Singularity uses SINGULARITY_RUN."
                    >
                      {runtimeOptions.map(([value, label]) => (
                        <option key={value} value={value}>
                          {label}
                        </option>
                      ))}
                    </AppField>
                    <AppField
                      name="runtimeVersion"
                      label="Runtime version"
                      description="Optional runtime version or supported version range."
                    />
                    <AppField
                      name="execSystemId"
                      label="Execution system ID"
                      required
                      description="ID of a Tapis system where you can run jobs. Use the ID from this portal’s tenant."
                    />
                    <AppField
                      name="jobType"
                      label="Job type"
                      type="select"
                      description="Default job type. FORK launches directly and BATCH uses a scheduler."
                    >
                      <option value="FORK">FORK</option>
                      <option value="BATCH">BATCH</option>
                    </AppField>
                    <details open>
                      <summary>Application attributes</summary>
                      <AppField
                        name="locked"
                        label="Lock this version"
                        type="checkbox"
                        description="Prevent updates to this application version."
                      />
                      <AppField
                        name="maxJobs"
                        label="Maximum jobs"
                        type="number"
                        min={-1}
                        description="Limit queued and running jobs for this application on a system. Use -1 for unlimited."
                      />
                      <AppField
                        name="maxJobsPerUser"
                        label="Maximum jobs per user"
                        type="number"
                        min={-1}
                        description="Limit queued and running jobs per user on a system. Use -1 for unlimited."
                      />
                    </details>
                    <details open>
                      <summary>Execution and archive settings</summary>
                      <AppField
                        name="isMpi"
                        label="Run as MPI"
                        type="checkbox"
                        description="Use an MPI launcher to run the application."
                      />
                      {executionFields.map(
                        ([name, label, description, type]) => (
                          <AppField
                            key={name}
                            name={name}
                            label={label}
                            description={description}
                            type={type}
                            min={type === 'number' ? 1 : undefined}
                          />
                        )
                      )}
                    </details>
                    <details open>
                      <summary>Inputs and parameters</summary>
                      <AppField
                        name="strictFileInputs"
                        label="Strict file inputs"
                        type="checkbox"
                        description="Only allow job submissions to use inputs named in this application."
                      />
                      {collections.map(([name, label, description]) => (
                        <AppField
                          key={name}
                          name={name}
                          label={label}
                          description={description}
                          type="textarea"
                        />
                      ))}
                      <AppField
                        name="tags"
                        label="Tags"
                        description="Optional comma-separated labels."
                      />
                    </details>
                    {status && <div role="alert">{status}</div>}
                  </Form>
                )}
                {step === 'overview' && (
                  <>
                    <p>
                      A Tapis application defines the software and settings you
                      use to run jobs on TACC computing resources.
                    </p>
                    <h2 className="h5">How it works</h2>
                    <ol>
                      <li>
                        Define your application with a container image or
                        executable archive and its configuration.
                      </li>
                      <li>
                        Choose an execution system that supports your runtime.
                      </li>
                      <li>
                        Find the registered application under My Apps and use it
                        to submit jobs.
                      </li>
                    </ol>
                    <h2 className="h5">Before you start</h2>
                    <ul>
                      <li>
                        Have an application ID, a version (such as{' '}
                        <code>1.0.0</code>), and the container image or executable
                        archive location ready. The execution system must be
                        able to access the image or archive.
                      </li>
                      <li>
                        Have the ID of an execution system where you can run
                        jobs, along with any credentials or allocation it
                        requires.
                      </li>
                    </ul>
                    <a
                      href="https://tapis.readthedocs.io/en/latest/technical/apps.html"
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      Tapis Applications documentation
                    </a>
                  </>
                )}
                {step === 'confirmation' && createdApp && (
                  <>
                    <p role="status">
                      <strong>{createdApp.id}</strong> version{' '}
                      <strong>{createdApp.version}</strong> was created
                      successfully.
                    </p>
                    <p>
                      You can find it under My Apps or open it now to submit a
                      job.
                    </p>
                    <Link
                      to={`${WORKBENCH}${APPLICATIONS}/${encodeURIComponent(createdApp.id)}?appVersion=${encodeURIComponent(createdApp.version)}`}
                      onClick={close}
                    >
                      Open {createdApp.id}
                    </Link>
                  </>
                )}
              </ModalBody>
              <ModalFooter>
                <Button onClick={close} disabled={isSubmitting}>
                  {step === 'confirmation' ? 'Done' : 'Cancel'}
                </Button>
                {step === 'form' && (
                  <SubmitButton
                    color="primary"
                    type="submit"
                    form="create-application-form"
                    disabled={isSubmitting}
                  >
                    {isSubmitting ? 'Creating…' : 'Create Application'}
                  </SubmitButton>
                )}
                {step === 'overview' && (
                  <Button type="primary" onClick={() => setStep('form')}>
                    Continue
                  </Button>
                )}
              </ModalFooter>
            </Modal>
          )}
        </Formik>
      )}
    </div>
  );
};

export default CreateApplication;
