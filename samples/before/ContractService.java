package com.example.dctm.legacy;

import com.documentum.fc.client.*;
import com.documentum.fc.common.*;
import java.util.*;

/**
 * Calibration sample — a realistic legacy DFC service.
 * Expected rules: DQL-010, DQL-020, DQL-021, DQL-022, DQL-023, DQL-024, plus statement-level rules.
 */
public class ContractService {

    /** DQL-022: one query per id. DQL-010: collection never closed on the exception path. */
    public List<String> getContractNames(IDfSession session, List<String> ids) throws DfException {
        List<String> names = new ArrayList<>();
        for (String id : ids) {
            IDfQuery q = new DfQuery("SELECT * FROM my_contract WHERE r_object_id = '" + id + "'");
            IDfCollection col = q.execute(session, IDfQuery.DF_EXEC_QUERY);
            while (col.next()) {
                names.add(col.getString("object_name"));
            }
            col.close();
        }
        return names;
    }

    /** DQL-023: user input concatenated straight into DQL. DQL-002: leading wildcard. */
    public IDfCollection search(IDfSession session, String userInput) throws DfException {
        String dql = "SELECT * FROM my_contract WHERE object_name LIKE '%" + userInput + "%'";
        return new DfQuery(dql).execute(session, IDfQuery.DF_READ_QUERY);
    }

    /** DQL-024: getObject() inside the result loop — an N+1 through the object layer. */
    public int countActive(IDfSession session) throws DfException {
        IDfCollection col = new DfQuery(
                "SELECT r_object_id FROM my_contract WHERE ANY r_version_label = 'CURRENT'")
                .execute(session, IDfQuery.DF_READ_QUERY);
        int n = 0;
        while (col.next()) {
            IDfSysObject obj = (IDfSysObject) session.getObject(col.getId("r_object_id"));
            if ("ACTIVE".equals(obj.getString("contract_status"))) {
                n++;
            }
        }
        col.close();
        return n;
    }
}
