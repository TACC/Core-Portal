import React from 'react';
import { Section as PageSection } from '_common';
import {
  SECTIONS,
  ACCOUNT_URL,
  DATA_AREAS,
  APPLICATION_EXAMPLES,
  TROUBLESHOOTING,
} from './gettingStartedContent';
import styles from './GettingStarted.module.css';

const ExternalLink = ({ href, children }) => (
  <a href={href} className="wb-link" target="_blank" rel="noopener noreferrer">
    {children}
  </a>
);

const Callout = ({ title, children }) => (
  <div className={styles.callout}>
    <strong>{title}</strong>
    <p>{children}</p>
  </div>
);

const SimpleTable = ({ headers, rows }) => (
  <div className={styles['table-wrapper']}>
    <table className={styles.table}>
      <thead>
        <tr>
          {headers.map((h) => (
            <th key={h}>{h}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map(([a, b]) => (
          <tr key={a}>
            <td>{a}</td>
            <td>{b}</td>
          </tr>
        ))}
      </tbody>
    </table>
  </div>
);

const Videos = ({ videos }) => {
  if (!videos?.length) return null;
  return (
    <div className={styles.videos}>
      <h4>Tutorial videos</h4>
      <ul>
        {videos.map(({ title, url }) => (
          <li key={url}>
            <ExternalLink href={url}>{title}</ExternalLink>
          </li>
        ))}
      </ul>
    </div>
  );
};

const Section = ({ id, number, title, videos, children }) => (
  <section id={id} className={styles.section}>
    <h2>
      {number}. {title}
    </h2>
    {children}
    <Videos videos={videos} />
  </section>
);

const GettingStarted = () => {
  const scrollTo = (e, id) => {
    e.preventDefault();
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth' });
  };

  const videosFor = (id) => SECTIONS.find((s) => s.id === id)?.videos;

  const content = (
    <div className={styles.root}>
      <p className={styles.subtitle}>
        Accessing computing, data, and applications on TACC resources
      </p>

      <section className={styles.intro}>
        <h2>About this guide</h2>
        <p>
          This guide describes how to use the LCCF portal to manage data, run
          applications, and monitor jobs on TACC resources. It follows the
          portal’s main navigation and covers the tasks users most commonly
          perform.
        </p>
        <h3>Who this guide is for</h3>
        <p>
          Researchers, students, and project team members who use the LCCF
          portal to work with data and applications on TACC resources. The User
          Portal is meant to meet the needs of both advanced users with HPC
          programming experience and users with no supercomputing experience.
        </p>
        <h3>How to use this guide</h3>
        <p>
          New users should begin with <strong>Before You Begin</strong> and{' '}
          <strong>Quick Start</strong>. The remaining sections serve as
          task-based reference. Applications, permissions, and project workflows
          may be configured differently for individual projects, so the options
          available to you may differ from those described here.
        </p>
      </section>

      <nav className={styles.toc} aria-label="Guide contents">
        <h2>Contents</h2>
        <ol>
          {SECTIONS.map(({ id, title }) => (
            <li key={id}>
              <a href={`#${id}`} onClick={(e) => scrollTo(e, id)}>
                {title}
              </a>
            </li>
          ))}
        </ol>
      </nav>

      <Section
        id="before-you-begin"
        number={1}
        title="Before You Begin"
        videos={videosFor('before-you-begin')}
      >
        <p>
          Complete the following account and access steps before running
          applications or using project data.
        </p>
        <h3>TACC account</h3>
        <p>
          Your TACC account is your key to TACC compute, data, tools and
          services including cloud, high-performance computing (HPC), and
          data-intensive resources. Accounts may be requested through the{' '}
          <ExternalLink href={ACCOUNT_URL}>TACC accounts page</ExternalLink>.
        </p>
        <h3>Multi-factor authentication (MFA)</h3>
        <p>
          MFA is required to authenticate to the LCCF Portal. After your account
          is approved, configure multi-factor authentication (MFA) through the{' '}
          <ExternalLink href={ACCOUNT_URL}>TACC accounts page</ExternalLink>.
          Supported options include Duo, Google Authenticator, and other
          authenticator applications.
        </p>
        <h3>Allocation and project access</h3>
        <p>
          An allocation provides access to computing time on a TACC system.
          Allocations may be requested through the{' '}
          <ExternalLink href="https://submit-tacc.xras.org/">
            TACC allocation request site
          </ExternalLink>{' '}
          or through the process established by your project.
        </p>
        <Callout title="LCCF portal access">
          A TACC account allows you to log in to the LCCF portal. Access to the
          LCCF portal tools and interactive capabilities requires an allocation
          with access to Horizon or Vista.
        </Callout>
      </Section>

      <Section
        id="quick-start"
        number={2}
        title="Quick Start"
        videos={videosFor('quick-start')}
      >
        <p>
          The following workflow outlines a sample path from signing in to
          retrieving the results of a submitted job. Steps within an application
          vary and may include settings such as job name, runtime, input
          location, or output location.
        </p>
        <ol>
          <li>Sign in with your TACC username, password, and MFA token.</li>
          <li>
            Review the Dashboard to see the resources and applications available
            to you.
          </li>
          <li>Open Data Files and upload the input data for your job.</li>
          <li>Open Applications and select the application to run.</li>
          <li>
            Complete the job input form, including the input data, job name,
            runtime, and output location.
          </li>
          <li>Submit the job.</li>
          <li>
            Monitor job status in History. When the job completes, History
            provides the path to the output files.
          </li>
          <li>Return to Data Files to preview or download the results.</li>
        </ol>
        <Callout title="Recommended first step">
          After signing in, review the Dashboard, which provides an overview of
          the resources, applications, storage, and job activity available to
          you.
        </Callout>
      </Section>

      <Section
        id="dashboard"
        number={3}
        title="Dashboard"
        videos={videosFor('dashboard')}
      >
        <p>
          The Dashboard is the starting point for viewing the resources
          available to you in the portal.
        </p>
        <h3>What the Dashboard shows</h3>
        <ul>
          <li>Data Files and storage systems you can access</li>
          <li>Applications available to you</li>
          <li>Jobs you have executed (history)</li>
          <li>Status of HPC systems</li>
        </ul>
        <p>
          After signing in, use the Dashboard to identify where your data is
          stored, which applications are available, and which jobs are running
          or have recently completed.
        </p>
        <Callout title="Note">
          The resources and applications displayed depend on your account,
          project permissions, and portal configuration.
        </Callout>
        <h3>My Tickets</h3>
        <p>
          My Tickets summarizes the support tickets you have submitted. When a
          ticket is created, the portal submits it to the support ticketing
          system and sends a confirmation email. The ticket can then be tracked
          through the portal.
        </p>
      </Section>

      <Section
        id="data-files"
        number={4}
        title="Data Files"
        videos={videosFor('data-files')}
      >
        <p>
          Data Files is the workspace for managing experiment, simulation, and
          analysis data.
        </p>
        <h3>Data areas</h3>
        <SimpleTable headers={['Area', 'Description']} rows={DATA_AREAS} />
        <p>Some portals also include Public Data, which is read-only.</p>
        <h3>Adding data and creating folders</h3>
        <p>Select Add to access the following actions:</p>
        <ul>
          <li>New Folder</li>
          <li>New Project</li>
          <li>File Upload</li>
          <li>Folder Upload</li>
        </ul>
        <h3>Finding data</h3>
        <p>
          Use Search to locate a file or folder. Search results are indexed and
          sorted alphabetically, which can be more efficient than browsing a
          large directory.
        </p>
        <h3>Managing files</h3>
        <p>Depending on your permissions, you may be able to:</p>
        <ul>
          <li>Rename a file</li>
          <li>Move a file to another folder</li>
          <li>Copy a file</li>
          <li>Preview a file</li>
          <li>Download a file</li>
          <li>Move a file to Trash</li>
        </ul>
        <Callout title="Permissions note">
          Rename, move, and copy operations require write permission. Available
          actions may differ between My Data, My Projects, and Community Data.
        </Callout>
        <h3>Suggested workflow</h3>
        <ol>
          <li>Open Data Files from the portal navigation.</li>
          <li>Select the appropriate data area.</li>
          <li>Browse to the destination folder or use Search.</li>
          <li>Use Add to upload files or create folders.</li>
          <li>Select a file to access the actions available to you.</li>
        </ol>
      </Section>

      <Section
        id="applications"
        number={5}
        title="Applications"
        videos={videosFor('applications')}
      >
        <p>
          Applications provides access to tools that run on HPC resources using
          data stored in your Data Files workspace.
        </p>
        <h3>Common uses</h3>
        <ul>
          <li>Simulations</li>
          <li>Data processing</li>
          <li>Data analysis</li>
          <li>Visualization</li>
          <li>Project-specific workflows</li>
        </ul>
        <h3>Application availability</h3>
        <p>
          Applications are configured for each portal according to project
          requirements. Users may select applications from the available library
          and manage them under My Apps.
        </p>
        <h3>Examples</h3>
        <SimpleTable
          headers={['Application', 'Description']}
          rows={APPLICATION_EXAMPLES}
        />
        <h3>Running an application</h3>
        <ol>
          <li>Select the application.</li>
          <li>Open its job input form.</li>
          <li>Select the data or folder the application should use.</li>
          <li>Enter the requested job information.</li>
          <li>Specify the runtime and the output or archive location.</li>
          <li>Submit the job.</li>
        </ol>
        <p>The fields on the job input form vary by application.</p>
        <Callout title="Project guidance">
          Project PIs are responsible for providing documentation on efficient
          use of project applications on HPC resources and for managing the
          project’s output archive storage allocation.
        </Callout>
        <Callout title="Requesting a new application">
          To request a new application, submit a ticket from your Dashboard. The
          project team will work with you to install the new workflow.
        </Callout>
      </Section>

      <Section
        id="allocations"
        number={6}
        title="Allocations"
        videos={videosFor('allocations')}
      >
        <p>
          Allocations provide access to the computing resources needed for your
          work. Before beginning substantial computing work, confirm that you
          have an allocation on the appropriate TACC system. When selecting a
          system, consider:
        </p>
        <ul>
          <li>Which TACC system is appropriate</li>
          <li>The computing resources required</li>
          <li>Queue characteristics</li>
          <li>Data and storage requirements</li>
          <li>Project or PI requirements</li>
        </ul>
        <p>
          For detailed information, consult the{' '}
          <ExternalLink href="https://docs.tacc.utexas.edu/">
            TACC system user guides
          </ExternalLink>
          . For questions about requesting or approving allocations for your
          project, please read the{' '}
          <ExternalLink href="https://tacc.utexas.edu/use-tacc/allocations/">
            TACC Allocations page
          </ExternalLink>
          .
        </p>
      </Section>

      <Section
        id="history"
        number={7}
        title="Job History"
        videos={videosFor('history')}
      >
        <p>
          Job history provides job monitoring and notifications, including the
          path to output files and the ability to relaunch submissions.
        </p>
        <h3>Available information and actions</h3>
        <ul>
          <li>A list of previous jobs</li>
          <li>Job status and completion details</li>
          <li>Output locations and job logs</li>
          <li>Dates, times, and application names</li>
          <li>Job actions, such as canceling a job</li>
        </ul>
      </Section>

      <Section
        id="system-status"
        number={8}
        title="System Status"
        videos={videosFor('system-status')}
      >
        <p>
          System Status shows the operational status of certain TACC
          supercomputers and current queue usage. Maintenance windows are
          announced through TACC news, which you can subscribe to through the{' '}
          <ExternalLink href={ACCOUNT_URL}>TACC accounts portal</ExternalLink>.
        </p>
        <h3>Information displayed</h3>
        <ul>
          <li>Systems and services represented</li>
          <li>Queue and resource availability</li>
        </ul>
      </Section>

      <Section
        id="managing-your-account"
        number={9}
        title="Managing Your Account"
        videos={videosFor('managing-your-account')}
      >
        <p>
          Account-related functions are available from the account menu, which
          is separate from the main left-hand navigation. Under My Account, you
          can:
        </p>
        <ul>
          <li>Update your profile information</li>
          <li>Change your password</li>
          <li>Request activation of licensed applications</li>
        </ul>
        <p>
          All changes must be made through the{' '}
          <ExternalLink href={ACCOUNT_URL}>TACC accounts page</ExternalLink>.
        </p>
      </Section>

      <Section
        id="troubleshooting"
        number={10}
        title="Troubleshooting and Support"
        videos={videosFor('troubleshooting')}
      >
        <p>
          The following table identifies a starting point for common issues.
        </p>
        <SimpleTable
          headers={['Issue', 'Suggested first step']}
          rows={TROUBLESHOOTING}
        />
        <h3>Requesting support</h3>
        <p>When requesting help, please include:</p>
        <ul>
          <li>The portal name</li>
          <li>The task you were attempting</li>
          <li>The approximate time of the issue</li>
          <li>The application or system involved</li>
          <li>Any error message you received</li>
        </ul>
      </Section>
    </div>
  );

  return (
    <PageSection
      header="Getting Started"
      contentShouldScroll
      contentLayoutName="oneColumn"
      content={content}
    />
  );
};

export default GettingStarted;
